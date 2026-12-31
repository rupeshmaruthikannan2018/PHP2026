"""What goes wrong in daily use: started twice, a busy port, a lost disk, people who join later."""

import copy
import http.client
import socket
import ssl
import threading
from datetime import datetime, timedelta, timezone

import pytest
from conftest import someone_trained
from consenttrace import backup, bundle, cli, project, verify
from consenttrace.coordinator import TrainingError
from consenttrace.demo_data import SCENARIOS
from consenttrace.redact import redact, residue
from consenttrace.scenario import NotPossible, Run
from consenttrace.server import Dashboard, make_server
from consenttrace.store import InUse

PASSWORD = "correct horse battery"


@pytest.fixture
def folder(tmp_path):
    out = project.template(tmp_path / "mine", 260)
    yield out
    SCENARIOS.pop("my-project", None)


def good(run):
    return verify.check(bundle.audit_bundle(run), bundle.trust_file(run)).ok


def test_two_programs_cannot_use_the_same_data(make_run, capsys):
    run = make_run()
    data = run.folder.parent
    with pytest.raises(InUse):
        Run(data, "health")
    with pytest.raises(InUse):
        backup.save(data, ["health"], data / "x.backup", PASSWORD)
    assert cli.main(["export", "--data", str(data), "--one-process"]) == 2
    assert "already open" in capsys.readouterr().err
    assert good(run)  # and nothing was touched
    run.close()
    Run(data, "health").close()


def test_a_busy_port_is_not_a_dead_end(make_run):
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        taken = other.getsockname()[1]
        server, url = make_server({"health": make_run(train=False)}, taken)
        assert str(taken) not in url
        server.server_close()


def test_the_timed_duties_survive_any_error(make_run, capsys):
    run = make_run()
    dash = Dashboard({"health": run})
    run.housekeep = lambda: 1 / 0
    dash.tidy()
    assert "has to wait" in capsys.readouterr().out


def lines(folder, name="clinic-a.csv"):
    return (folder / name).read_text(encoding="utf-8").splitlines()


@pytest.mark.parametrize("columns,first,second,why", [
    ("person_id", ["A-1"], ["a 1"], "person_id"),
    ("name,phone", ["Asha", "98400 12345"], ["ASHA", "+919840012345"], "phone"),
    ("aadhaar", ["1234 5678 9012"], ["123456789012"], "aadhaar"),
])
def test_one_person_twice_is_noticed(folder, columns, first, second, why):
    new = folder / "new.csv"
    base = "age,sex,bmi,sugar,diabetes,consent,consent_date,adult"
    row = "50,F,25,100,0,yes,2026-01-05,yes"
    new.write_text(f"{columns},{base}\n" + "".join(f"{','.join(c)},{row}\n" for c in (first, second)), encoding="utf-8")
    name = project.load(folder)
    with pytest.raises(project.ProjectError, match=rf"line 3 and line 2 are the same person \({why}\)"):
        project.rows(SCENARIOS[name], 1.8e9, {"clinic-a": new})
    new.write_text(new.read_text(encoding="utf-8").replace(row, row.replace("yes,2026", "no,2026"), 1), encoding="utf-8")
    assert len(project.rows(SCENARIOS[name], 1.8e9, {"clinic-a": new})) == 2


def test_people_join_later_and_everyone_is_trained_again(folder, tmp_path):
    name = project.load(folder)
    run = cli.build(tmp_path / "data", name)
    try:
        dash = Dashboard({name: run})
        assert dash.state(name)["joined"] == 0
        head, *old = lines(folder)
        cells = [r.split(",") for r in old[:40]]
        late = folder / "late.csv"
        late.write_text("\n".join([head, *(",".join([f"L-{i}", *c[1:7], "yes", *c[8:]]) for i, c in enumerate(cells))]),
                        encoding="utf-8")
        assert run.add_people("clinic-a", late) == (40, 0)
        with pytest.raises(NotPossible, match="L-0 already has a live consent"):
            run.add_people("clinic-a", late)
        state = dash.state(name)
        assert state["joined"] == 40 and state["canStartOver"]
        before, epsilon = run.coordinator.last_release()["index"], run.coordinator.epsilon()
        run.rebuild(everyone=True)
        assert run.coordinator.last_release()["index"] > before and run.coordinator.epsilon() > epsilon
        ids = [r.split(",") for r in (run.folder / "consent-ids" / "clinic-a.csv").read_text().splitlines()]
        joined = {r[3] for r in ids if r[2].startswith("L-")}
        used = {c for r in run.providers for leaf in r.evidence(
            [bundle.step_key(e) for d in run.coordinator.lineage().values() for e in d.values()])["leaves"].values()
            for c in [leaf["consentId"]]}
        assert joined & used and good(run) and dash.state(name)["joined"] == 0
        run.withdraw([next(iter(joined))])  # who left may come back with a new consent
        some = next(r[1] for r in ids if r[2] == "L-1")
        assert some
    finally:
        run.close()


def test_training_everyone_again_is_refused_before_the_limit(make_run):
    run = make_run(overrides={"privacy": {"epsilonCap": 1.0}})
    times = 0
    while run.coordinator.can_start_over() and times < 15:
        run.coordinator.remediate(everyone=True)
        times += 1
    served = run.coordinator.model()
    with pytest.raises(TrainingError, match="privacy limit"):
        run.rebuild(everyone=True)
    assert times and list(run.coordinator.model()) == list(served) and good(run)


def test_an_interrupted_full_training_is_finished(make_run):
    run = make_run()
    co, real, calls = run.coordinator, run.coordinator._round, []

    def stop(*a):
        calls.append(a)
        if len(calls) == 4:
            raise KeyboardInterrupt
        return real(*a)

    co._round = stop
    with pytest.raises(KeyboardInterrupt):
        run.rebuild(everyone=True)
    co._round = real
    assert co.store.get("served", "models") == {} and run.rebuild_by() and good(run)
    run.rebuild()
    assert len(co.model()) == 2 and good(run)


def test_backup_and_restore(make_run, tmp_path):
    run = make_run()
    _, _, who = someone_trained(run)
    data, file = run.folder.parent, tmp_path / "all.backup"
    run.close()
    with pytest.raises(backup.BackupError, match="at least"):
        backup.save(data, ["health"], file, "short")
    assert backup.save(data, ["health"], file, PASSWORD) == ["health"]
    raw = file.read_bytes()
    assert who.encode() not in raw and b"SQLite" not in raw
    with pytest.raises(backup.BackupError, match="wrong"):
        backup.restore(file, tmp_path / "new", "another password")
    with pytest.raises(backup.BackupError, match="already exists"):
        backup.restore(file, data, PASSWORD)
    file.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    with pytest.raises(backup.BackupError, match="damaged"):
        backup.restore(file, tmp_path / "new", PASSWORD)
    file.write_bytes(raw)
    assert not (tmp_path / "new").exists()
    assert backup.restore(file, tmp_path / "new", PASSWORD)[0] == ["health"]
    again = Run(tmp_path / "new", "health", run.test_clock)
    try:
        assert good(again) and again.withdraw([who])[0] == 1
    finally:
        again.close()


def certificate(folder):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key, name = ec.generate_private_key(ec.SECP256R1()), x509.Name(
        [x509.NameAttribute(x509.NameOID.COMMON_NAME, "consent.example")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("consent.example")]), False)
            .sign(key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    (folder / "c.pem").write_bytes(cert.public_bytes(pem))
    (folder / "k.pem").write_bytes(key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return str(folder / "c.pem"), str(folder / "k.pem")


def test_other_computers_need_tls_and_the_right_name(make_run, tmp_path):
    runs = {"health": make_run()}
    for where in ({"host": "0.0.0.0"}, {"host": "0.0.0.0", "public": "consent.example"},
                  {"public": "http://consent.example"}, {"public": "https://consent.example/x"}):
        with pytest.raises(NotPossible):
            make_server(runs, 0, **where)
    cert, key = certificate(tmp_path)
    server, url = make_server(runs, 0, "secret", "0.0.0.0", "https://consent.example", cert, key)
    assert url == "https://consent.example/#secret" and server.dash.state("health")["public"]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    context = ssl.create_default_context(cafile=cert)

    def ask(host):
        link = http.client.HTTPSConnection("127.0.0.1", port, timeout=10, context=context)
        link.sock = context.wrap_socket(socket.create_connection(("127.0.0.1", port), 10), server_hostname="consent.example")
        link.request("GET", "/api/state", headers={"Host": host, "X-Token": "secret"})
        status = link.getresponse().status
        link.close()
        return status

    stalled = socket.create_connection(("127.0.0.1", port))  # says nothing, and must not block others
    try:
        assert ask("consent.example") == 200 and ask("evil.example") == 403
    finally:
        stalled.close()
        server.shutdown()
        server.server_close()


def test_a_wrong_password_or_file_is_said_in_words(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("CONSENTTRACE_PASSWORD", PASSWORD)
    assert cli.main(["backup", "--data", str(tmp_path / "none")]) == 2
    (tmp_path / "x").write_bytes(b"hello")
    assert cli.main(["restore", str(tmp_path / "x"), "--data", str(tmp_path / "d")]) == 2
    assert cli.main(["restore", str(tmp_path / "missing")]) == 2
    said = capsys.readouterr().err
    assert "nothing to back up" in said and "not a ConsentTrace backup" in said and "Traceback" not in said


def test_changed_synthetic_totals_and_keys_are_noticed(evidence):
    run, whole, trust = evidence
    index = str(run.coordinator.live_synthetic()["index"])
    bad = copy.deepcopy(whole)
    provider = next(iter(bad["payloads"][index]))
    bad["payloads"][index][provider] = "AAAA" + bad["payloads"][index][provider][4:]
    assert not verify.check(bad, trust).ok
    bad = copy.deepcopy(whole)
    bad["log"].pop()  # hide the newest entry
    assert not verify.check(bad, trust).ok
    bad = copy.deepcopy(whole)
    bad["keys"]["auditor"] = bad["keys"]["coordinator"]
    assert not verify.check(bad, trust).ok and verify.check(whole, trust).ok


@pytest.mark.parametrize("note,secret", [
    ("आधार २३४१ २३४१ २३४६ मरीज शिवरामन", "शिवरामन"),
    ("நோயாளி சிவராமன் வந்தார்", "சிவராமன்"),
    ("mail siva dot k at gmail dot com", "siva"),
    ("GST 33ABCPK1234F1Z5 on file", "ABCPK"),
    ("Father name: Kannan Pillai, wife Selvi", "Pillai"),
    ("Aadhaar: 2341  2341  2346", "2341"),
    ("UHID 00918273, MRN: AP/22/4471", "00918273"),
    ("+91 (984) 011-2233 call after 5", "2233"),
    ("follow @siva_kannan61", "kannan61"),
])
def test_more_hidden_identifiers(note, secret):
    clean, _ = redact(note, {"name": "Sivaraman Kannan"})
    assert secret not in clean or residue(clean)


def test_a_receipt_cannot_leave_things_out(make_run):
    run = make_run()
    _, _, who = someone_trained(run)
    trust = bundle.trust_file(run)
    receipt = bundle.personal_receipt(run, who)
    assert verify.check(receipt, trust).ok
    run.withdraw([who])
    run.rebuild()
    gone = bundle.personal_receipt(run, who)
    assert verify.check(gone, trust).ok
    for spoil in (lambda r: r["uses"].pop(), lambda r: r["custody"].update(state="erased"),
                  lambda r: r["uses"][0].update(inCurrentModel=not r["uses"][0]["inCurrentModel"]),
                  lambda r: r.update(revokedAt=None if r["revokedAt"] else 5.0),
                  lambda r: r.update(statements={**r["statements"], "provider": r["statements"]["modelBuilder"]})):
        for original in (receipt, gone):
            bad = copy.deepcopy(original)
            spoil(bad)
            assert not verify.check(bad, trust).ok
