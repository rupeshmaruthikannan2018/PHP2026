"""Every party on its own network address, with TLS, delay, lost packets, pulled cables and a killed auditor.

    sudo python experiments/network_lab.py [people]        (Linux with iproute2)

Each party runs in its own network namespace, which is a separate network stack with its own address.
They share one kernel and one clock, so this is close to several computers but is not several computers.
The numbers go to experiments/results/network.json.
"""

import datetime
import ipaddress
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

from consenttrace import bundle, verify  # noqa: E402
from consenttrace.coordinator import Offline, TrainingError  # noqa: E402
from consenttrace.remote import Remote  # noqa: E402
from consenttrace.scenario import Run, our_keys  # noqa: E402

NAMES = ["builder", "data-auditor", "consent-manager", "hospital-a", "hospital-b", "hospital-c"]
ADDRESS = {n: f"10.77.0.{i + 10}" for i, n in enumerate(NAMES)}
SPACE = {n: f"ct{i}" for i, n in enumerate(NAMES)}
PORT = 9100


def ip(*args, check=True):
    subprocess.run(["ip", *args], check=check, capture_output=not check)


def wire():
    ip("link", "add", "ctbr", "type", "bridge")
    ip("link", "set", "ctbr", "up")
    for name in NAMES:
        space = SPACE[name]
        ip("netns", "add", space)
        ip("link", "add", f"{space}v", "type", "veth", "peer", "name", "eth0", "netns", space)
        ip("link", "set", f"{space}v", "master", "ctbr", "up")
        ip("-n", space, "addr", "add", f"{ADDRESS[name]}/24", "dev", "eth0")
        ip("-n", space, "link", "set", "lo", "up")
        ip("-n", space, "link", "set", "eth0", "up")
        slow = subprocess.run(["tc", "-n", space, "qdisc", "add", "dev", "eth0", "root", "netem", "delay", "10ms", "loss", "0.5%"],
                              capture_output=True, text=True, check=False)
    return "10 ms and 0.5% loss each way" if slow.returncode == 0 else f"none added ({slow.stderr.strip().splitlines()[-1]})"


def unwire():
    for name in NAMES:
        ip("netns", "del", SPACE[name], check=False)
    ip("link", "del", "ctbr", check=False)


def certificates(folder):
    """One authority of our own, and a certificate per party for its address."""
    now = datetime.datetime.now(datetime.timezone.utc)

    def make(name, issuer=None, issuer_key=None, address=None):
        key, who = ec.generate_private_key(ec.SECP256R1()), x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        b = (x509.CertificateBuilder().subject_name(who).issuer_name(issuer or who).public_key(key.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(minutes=5))
             .not_valid_after(now + datetime.timedelta(days=2))
             .add_extension(x509.BasicConstraints(ca=issuer is None, path_length=None), critical=True)
             .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
             .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key((issuer_key or key).public_key()), critical=False))
        if issuer is None:
            b = b.add_extension(x509.KeyUsage(*[i in (5, 6) for i in range(9)]), critical=True)
        if address:
            b = b.add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]), critical=False)
        cert = b.sign(issuer_key or key, hashes.SHA256())
        (folder / f"{name}.crt").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (folder / f"{name}.key").write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        return who, key

    who, key = make("ca")
    make("other-ca")
    for name in NAMES[1:]:
        make(name, who, key, ADDRESS[name])


def start(folder, name):
    """Start one party in its own namespace, with its own folder. Returns the process and its key."""
    kind = {"data-auditor": "auditor", "consent-manager": "manager"}.get(name, "provider")
    own = folder / name
    own.mkdir(exist_ok=True)
    process = subprocess.Popen(
        ["ip", "netns", "exec", SPACE[name], sys.executable, "-m", "consenttrace", "party", "--kind", kind, "--name", name,
         "--store", str(own / "store.db"), "--peers", str(folder / "peers.json"), "--host", ADDRESS[name], "--port", str(PORT),
         "--cert", str(folder / f"{name}.crt"), "--key", str(folder / f"{name}.key"),
         *(["--providers", str(folder / "providers.json")] if kind == "auditor" else [])],
        stdout=subprocess.PIPE, cwd=ROOT, env={**os.environ, "SSL_CERT_FILE": str(folder / "ca.crt")})
    return process, json.loads(process.stdout.readline())["key"]


def main(people):
    folder, out, processes = Path(tempfile.mkdtemp()), {}, {}
    unwire()
    try:
        out["added delay"] = wire()
        certificates(folder)
        peers = our_keys(folder / "builder", "health")
        ca = str(folder / "ca.crt")
        providers = NAMES[3:]
        (folder / "peers.json").write_text(json.dumps(peers))
        (folder / "providers.json").write_text(json.dumps(
            {n: {"url": f"https://{ADDRESS[n]}:{PORT}", "ca": ca} for n in providers}))
        keys = {}
        for name in NAMES[1:]:
            processes[name], keys[name] = start(folder, name)
            if name == "data-auditor":  # providers open records only to it
                (folder / "peers.json").write_text(json.dumps({**peers, "auditor": keys[name]}))
        parties = {n: {"url": f"https://{ADDRESS[n]}:{PORT}", "key": keys[n], "ca": ca} for n in NAMES[1:]}
        (folder / "parties.json").write_text(json.dumps({"parties": parties, "people": people, "delay": out["added delay"]}))
        inside = subprocess.Popen(["ip", "netns", "exec", SPACE["builder"], sys.executable, __file__, "--inside", str(folder)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        for line in inside.stdout:  # the builder asks for its auditor to be killed and started again
            if line.startswith("CALL "):
                what, name = line.split()[1:]
                if what == "kill":
                    pid = subprocess.run(["ip", "netns", "pids", SPACE[name]], capture_output=True, text=True, check=True).stdout.split()
                    for p in pid:
                        os.kill(int(p), signal.SIGKILL)
                    processes[name].wait()
                else:
                    processes[name], key = start(folder, name)
                    assert key == keys[name]
                inside.stdin.write("done\n")
                inside.stdin.flush()
            else:
                print(line, end="", flush=True)
        return inside.wait()
    finally:
        for process in processes.values():
            process.terminate()
        unwire()


def ask(what, name):
    print("CALL", what, name, flush=True)
    sys.stdin.readline()


def cable(name, state):
    ip("-n", SPACE[name], "link", "set", "eth0", state)


def timed(work):
    start = time.time()
    return work(), round(time.time() - start, 1)


def inside(folder):
    """The model builder's side: it reaches the others over the network only."""
    given = json.loads((folder / "parties.json").read_text())
    parties, out = given["parties"], {"people": given["people"], "delay and loss": given["delay"], "checks": {}}

    def step(name, ok, note=""):
        out["checks"][name] = {"ok": bool(ok), "note": note}
        print("ok  " if ok else "FAIL", name, note, flush=True)

    run = Run(folder / "builder", "health", parties=parties)
    _, out["set-up seconds"] = timed(lambda: run.set_up(given["people"], {"training": {"shards": 2, "rounds": 20}, "privacy": {"epsilonCap": 6.0}}))
    co = run.coordinator
    _, out["training seconds"] = timed(co.train)
    co.synthesise()
    _, out["release seconds, with the auditor redoing every step"] = timed(co.release)
    step("trained and released over TLS", co.model(), f"{out['training seconds']} s for {len(co.log)} log entries")

    where, key = parties["hospital-a"]["url"], parties["hospital-a"]["key"]
    try:
        socket.create_connection(("127.0.0.1", PORT), 1)
        step("no party can be reached on the builder's own address", False)
    except OSError:
        step("no party can be reached on the builder's own address", True)
    for name, make in {
            "a certificate from another authority is refused": lambda: Remote("provider", "hospital-a", where, key, {"trainer": co.signer}, str(folder / "other-ca.crt")).ping(),
            "a party that answers with another key is refused": lambda: Remote("provider", "hospital-a", where, parties["hospital-b"]["key"], {"trainer": co.signer}, str(folder / "ca.crt")).ping(),
            "an address without TLS is refused": lambda: Remote("provider", "hospital-a", where.replace("https", "http"), key, {"trainer": co.signer}).ping()}.items():
        try:
            make()
            step(name, False)
        except (Offline, ValueError) as error:
            step(name, True, str(error))

    def someone(shard, provider):
        entry = co.lineage()[shard][1]
        mine = next(p for p in run.providers if p.name == provider)
        return mine.evidence([f"{shard}/1/{entry['gen']}"])["leaves"]

    leaves = someone(0, "hospital-a")
    who = next(iter(leaves.values()))["consentId"]
    cable("hospital-a", "down")
    try:
        _, seconds = timed(lambda: run.withdraw([who]))
        step("a withdrawal while the hospital is cut off reports it", False)
    except TrainingError as error:
        step("a withdrawal while the hospital is cut off reports it", True, str(error))
    try:
        co.model()
        step("no answer from the model while nobody can tell", False)
    except TrainingError as error:
        step("no answer from the model while nobody can tell", True, str(error))
    step("the withdrawal itself was recorded at once", run.manager.revoked_at(who))
    step("the record is reported as still to seal", "hospital-a" in run.owed()["unknown"])
    cable("hospital-a", "up")
    time.sleep(1)
    run.housekeep()
    step("sealed when the cable is back, with nobody pressing anything", run.trace(who)["custody"]["state"] == "sealed")
    _, out["rebuild seconds"] = timed(run.rebuild)
    step("rebuilt without the person", run.trace(who)["rebuilt"])

    who = next(iter(someone(1, "hospital-b").values()))["consentId"]
    run.withdraw([who])
    cable("hospital-c", "down")
    try:
        run.rebuild()
        step("no new release while a hospital behind the model cannot be asked", False)
    except (TrainingError, Offline) as error:
        step("no new release while a hospital behind the model cannot be asked", True, str(error))
    cable("hospital-c", "up")
    time.sleep(1)
    run.rebuild()
    step("rebuilt as soon as it answers again", not co.blockers() and co.model())

    who = next(iter(someone(0, "hospital-b").values()))["consentId"]
    run.withdraw([who])
    ask("kill", "data-auditor")
    try:
        run.rebuild()
        step("no release while the auditor is gone", False)
    except (TrainingError, Offline) as error:
        step("no release while the auditor is gone", True, str(error))
    ask("start", "data-auditor")
    run.rebuild()
    step("released after the auditor came back", not co.blockers() and co.model())

    evidence, trust = bundle.audit_bundle(run), bundle.trust_file(run)
    report = verify.check(evidence, trust, 1)
    step("the independent checker accepts all of it", report.ok, f"{report.traced} uses of a record traced")
    step("the passport holds", verify.check(run.passport(), trust, file=run.model_file()).ok)
    out["all passed"] = all(c["ok"] for c in out["checks"].values())
    run.close()
    (Path(__file__).parent / "results" / "network.json").write_text(json.dumps(out, indent=2) + "\n")
    print("ALL PASSED" if out["all passed"] else "SOMETHING FAILED")
    return 0 if out["all passed"] else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inside"]:
        sys.exit(inside(Path(sys.argv[2])))
    sys.exit(main(int(sys.argv[1]) if len(sys.argv) > 1 else 1200))
