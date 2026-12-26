"""End-to-end proof on emulators: normal work keeps working, attacks stop working.

    python lab/run.py --work /tmp/trimguard-lab --kube-bin DIR [--skip-localstack]

Needs terraform, opa, Docker (for LocalStack), moto and, for the cluster part, the
kube-apiserver, kubectl and etcd binaries. See the README for where to get them.

1. Terraform builds the shop on LocalStack. Its normal work runs there and is recorded.
2. TrimGuard reads the code, the record and Terraform's state, and writes its changes.
3. The same shop runs on Moto with IAM checks switched on, first with the old policies,
   then with the new ones. LocalStack's free version does not check IAM; Moto does, for
   the action and, through moto_server.py, the resource of each call.
4. The cluster part runs on a real Kubernetes API server.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import aws_side  # noqa: E402
import k8s_side  # noqa: E402

from trimguard.tfverify import binary as terraform  # noqa: E402

LOCALSTACK, MOTO = "http://localhost:4566", "http://localhost:5000"


def tf(folder: Path, *args) -> str:
    run = subprocess.run([terraform(), f"-chdir={folder}", *args], capture_output=True, text=True)
    if run.returncode:
        raise RuntimeError(run.stderr[-3000:])
    return run.stdout


def up(url: str) -> bool:
    try:
        return urllib.request.urlopen(url, timeout=3).status == 200
    except OSError:
        return False


def wait(url: str):
    for _ in range(90):
        if up(url):
            return
        time.sleep(1)
    raise RuntimeError(f"{url} did not come up")


def moto_server() -> subprocess.Popen | None:
    """Start Moto unless it is already up."""
    if up(f"{MOTO}/moto-api/"):
        return None
    server = subprocess.Popen([sys.executable, str(HERE / "moto_server.py"), "-p", "5000"], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env={**os.environ, "MOTO_IAM_LOAD_MANAGED_POLICIES": "true"})
    wait(f"{MOTO}/moto-api/")
    return server


def restart_localstack():
    """LocalStack keeps its state in memory, so a restart empties it."""
    health = f"{LOCALSTACK}/_localstack/health"
    urllib.request.urlopen(urllib.request.Request(health, method="POST", data=b'{"action": "restart"}',
                                                  headers={"Content-Type": "application/json"}), timeout=30)
    time.sleep(3)
    wait(health)


def copy_shop(to: Path, endpoint: str) -> Path:
    shutil.rmtree(to, ignore_errors=True)
    shutil.copytree(HERE / "shop", to, ignore=shutil.ignore_patterns("k8s", ".terraform*", "*.tfstate*"))
    (to / "app.zip").write_bytes(aws_side.zipped())
    (to / "terraform.tfvars").write_text(f'endpoint = "{endpoint}"\n')
    tf(to, "init", "-no-color")
    return to


def trimguard(out: Path, *args) -> dict:
    subprocess.run([sys.executable, "-m", "trimguard", *map(str, args), "--out", str(out)], check=True,
                   cwd=HERE.parent)
    return json.loads((out / "report.json").read_text())


def enforce(on: bool):
    """Moto checks permissions only after a set number of calls; 0 means from now on."""
    req = urllib.request.Request(f"{MOTO}/moto-api/reset-auth", method="POST", data=b"0" if on else b"inf",
                                 headers={"Content-Type": "text/plain"})
    urllib.request.urlopen(req, timeout=10)


def moto_round(folder: Path) -> tuple[dict, dict]:
    """Build the shop on an empty Moto, switch IAM on, do the work, then attack."""
    urllib.request.urlopen(urllib.request.Request(f"{MOTO}/moto-api/reset", method="POST"), timeout=30)
    enforce(False)
    tf(folder, "apply", "-auto-approve", "-no-color")
    shop = aws_side.Shop(MOTO)
    shop.seed()
    work, attacks = shop.work(), shop.attacks()
    enforce(True)
    try:
        return aws_side.attempt(work), aws_side.attempt(attacks)
    finally:
        enforce(False)


def blind_copy(source: Path, to: Path):
    """What a tool gets when it reads 'not in the logs' as 'not used'."""
    code = ("import trimguard.visibility as v; v.Coverage.sees = lambda *a: (True, '');"
            "from trimguard.cli import main; import sys; sys.exit(main(sys.argv[1:]))")
    return [sys.executable, "-c", code, "--terraform", str(to), "--cloudtrail", str(source), "--apply",
            "--out", str(to.parent / "naive-out")]


def aws(work: Path, days: int) -> dict:
    ls, moto = work / "localstack", work / "moto"
    # Start empty, so that a second run on the same container works too.
    restart_localstack()
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda x: copy_shop(*x), [(ls, LOCALSTACK), (moto, MOTO)]))
        first = pool.submit(moto_round, moto)
        tf(ls, "apply", "-auto-approve", "-no-color")
        calls = aws_side.record(LOCALSTACK, work / "cloudtrail.json", days)
        (work / "state.json").write_text(tf(ls, "show", "-json"))
        report = trimguard(work / "out", "--terraform", ls, "--cloudtrail", work / "cloudtrail.json", "--trail",
                           HERE / "trail.json", "--state", work / "state.json", "--terraform-plan", "--apply")
        old = first.result()
    before_apply = tf(ls, "apply", "-auto-approve", "-no-color")
    again = tf(ls, "plan", "-no-color", "-detailed-exitcode")
    naive = copy_shop(work / "naive", MOTO)
    run = subprocess.run(blind_copy(work / "cloudtrail.json", naive), cwd=HERE.parent, capture_output=True, text=True)
    if run.returncode:
        raise RuntimeError(run.stderr)
    for f in ls.rglob("*.tf"):
        if ".terraform" not in f.parts:
            shutil.copy(f, moto / f.relative_to(ls))
    (moto / "terraform.tfstate").unlink()
    new = moto_round(moto)
    guess = moto_round(naive)
    return {"recorded calls": calls, "stats": report["stats"], "terraform plan": report["terraform_plan"]["ok"],
            "localstack apply": before_apply.strip().splitlines()[-1], "second plan": "No changes" in again,
            "work": {"old": old[0], "new": new[0], "naive": guess[0]},
            "attacks": {"old": old[1], "new": new[1], "naive": guess[1]}}


def kubernetes(work: Path, bins: Path) -> dict:
    folder = work / "k8s"
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(HERE / "shop" / "k8s", folder)
    shutil.rmtree(work / "kube", ignore_errors=True)
    api = k8s_side.ApiServer(bins, work / "kube")
    try:
        api.kubectl("apply", "-f", str(folder / "cluster.yaml"))
        api.seed()
        jobs = k8s_side.work(api)
        old_work = k8s_side.attempt(jobs)
        time.sleep(1)
        k8s_side.spread(api.audit, work / "audit.jsonl")
        old_attacks = k8s_side.attempt(k8s_side.attacks(api))
        trimguard(work / "out-k8s", "--k8s", folder, "--k8s-audit", work / "audit.jsonl", "--audit-policy",
                  HERE / "audit-policy.yaml", "--apply")
        api.kubectl("apply", "-f", str(folder / "cluster.yaml"))
        api.kubectl("delete", "clusterrolebinding", "shop-dashboard")  # what the pull request asks for
        time.sleep(1)
        found = {"work": {"old": old_work, "new": k8s_side.attempt(jobs)},
                 "attacks": {"old": old_attacks, "new": k8s_side.attempt(k8s_side.attacks(api))}}
        time.sleep(1)
        before = len(api.audit.read_text().splitlines())
        rare = k8s_side.yearly(api)
        broken = k8s_side.attempt(rare)
        time.sleep(1)
        (work / "later.jsonl").write_text("\n".join(api.audit.read_text().splitlines()[before:]))
        trimguard(work / "out-back", "--k8s", folder, "--k8s-audit", work / "later.jsonl", "--restore",
                  work / "out-k8s" / "report.json", "--apply")
        api.kubectl("apply", "-f", str(folder / "cluster.yaml"))
        time.sleep(1)
        found["given back"] = {"refused": broken, "repaired": k8s_side.attempt(rare)}
        found["attacks"]["after giving back"] = k8s_side.attempt(k8s_side.attacks(api))
        return found
    finally:
        api.stop()


def table(title: str, columns: dict) -> list[str]:
    names = list(columns)
    out = [f"\n{title}", f"{'':42}" + "".join(f"{n:>19}" for n in names)]
    for key in columns[names[0]]:
        out.append(f"{key:42}" + "".join(f"{columns[n][key]:>19}" for n in names))
    return out


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--work", type=Path, default=Path("/tmp/trimguard-lab"))
    p.add_argument("--kube-bin", type=Path)
    p.add_argument("--days", type=int, default=120)
    p.add_argument("--only", choices=["aws", "k8s"])
    args = p.parse_args()
    args.work.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("AWS_EC2_METADATA_DISABLED", "true")
    results, started = {}, []
    if args.only != "k8s":
        if not up(f"{LOCALSTACK}/_localstack/health"):
            raise SystemExit("LocalStack is not running. See the README for the docker command.")
        started += filter(None, [moto_server()])
    try:
        if args.only != "k8s":
            results["aws"] = aws(args.work, args.days)
        if args.kube_bin and args.only != "aws":
            results["kubernetes"] = kubernetes(args.work, args.kube_bin)
    finally:
        for s in started:
            s.terminate()
    (args.work / "results.json").write_text(json.dumps(results, indent=1))
    ok = True
    for part, r in results.items():
        print("\n".join(table(f"{part}: normal work", r["work"]) + table(f"{part}: attacks", r["attacks"])))
        ok &= all(v == "allowed" for v in r["work"]["old"].values())
        ok &= all(v == "allowed" for v in r["work"]["new"].values())
        ok &= all(v == "allowed" for v in r["attacks"]["old"].values())
        ok &= all(v == "denied" for v in r["attacks"]["new"].values())
        if "given back" in r:
            print("\n".join(table(f"{part}: a rare job", r["given back"])))
            ok &= all(v == "denied" for v in r["given back"]["refused"].values())
            ok &= all(v == "allowed" for v in r["given back"]["repaired"].values())
            ok &= all(v == "denied" for v in r["attacks"]["after giving back"].values())
    print("\nPASS" if ok else "\nFAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
