"""Parties as separate programs, and the rules on who may call what."""

import json
import threading

import pytest
from conftest import SMALL, someone_trained
from consenttrace import bundle, cli, verify
from consenttrace.consent import ConsentManager
from consenttrace.coordinator import Offline, TrainingError
from consenttrace.crypto import Signer
from consenttrace.remote import LocalParty, Remote, make_party_server
from consenttrace.scenario import Run
from consenttrace.store import Store


def test_full_run_with_separate_programs(tmp_path, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "rdatasets", None)
    run = Run(tmp_path, "health", separate=True)
    try:
        run.set_up(400, SMALL)
        co = run.coordinator
        assert len({p.process.pid for p in run.processes.values()}) == 5
        co.train()
        co.synthesise()
        co.release()
        assert verify.check(bundle.audit_bundle(run), bundle.trust_file(run)).ok

        # The trainer's own connection cannot ask who was in a batch or read a record.
        for method in ("evidence", "open_steps", "record_of", "sealed_copy", "ingest"):
            with pytest.raises(AttributeError):
                getattr(co.providers["hospital-a"], method)

        # Only the auditor's own key opens records for inspection, and only the trainer asks it to.
        for party, method in ((run.provider("hospital-a"), "open_steps"), (co.auditor, "sign")):
            with pytest.raises(AttributeError):
                getattr(party, method)
        run.processes["data-auditor"].process.kill()
        run.processes["data-auditor"].process.wait()
        with pytest.raises(TrainingError, match="data-auditor did not answer"):
            co._inspect(co.log[1:2])
        run.start_party("data-auditor")
        assert co._inspect(co.log[1:2]) == []

        # Kill one provider for real. The model pauses on a withdrawal, then recovers.
        run.processes["hospital-c"].process.kill()
        run.processes["hospital-c"].process.wait()
        steps = [bundle.step_key(e) for e in co.lineage()[0].values()]
        leaf = run.provider("hospital-a").evidence(steps)["leaves"]["0"]
        with pytest.raises(Exception, match="offline"):
            run.withdraw([leaf["consentId"]])
        run.start_party("hospital-c")
        co.remediate()
        assert len(co.model()) == 2
        assert verify.check(bundle.audit_bundle(run), bundle.trust_file(run)).ok
    finally:
        run.close()
    assert all(not p.running for p in run.processes.values())

    again = Run(tmp_path, "health", separate=True)  # everything is still there
    try:
        assert len(again.coordinator.model()) == 2
    finally:
        again.close()


@pytest.fixture
def manager():
    party = ConsentManager("cm", Store(":memory:"), lambda: 1.0)
    party.publish()
    trainer, auditor = Signer(), Signer()
    server = make_party_server("manager", party, {"trainer": trainer.public, "auditor": auditor.public})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    yield party, url, trainer, auditor
    server.shutdown()
    server.server_close()


def test_strangers_wrong_roles_and_wrong_servers(manager):
    party, url, trainer, auditor = manager
    good = Remote("manager", "cm", url, party.public, {"trainer": trainer})
    assert good.latest()[0]["seq"] == 0 and isinstance(good.latest()[1], bytes)
    with pytest.raises(RuntimeError, match="may not"):
        Remote("manager", "cm", url, party.public, {"trainer": Signer()}).latest()
    with pytest.raises(RuntimeError, match="may not"):
        Remote("manager", "cm", url, party.public, {"desk": auditor}).revoke([])
    with pytest.raises(Offline, match="not signed"):
        Remote("manager", "cm", url, Signer().public, {"trainer": trainer}).latest()
    with pytest.raises(ValueError, match="https"):
        Remote("manager", "cm", "http://10.0.0.5:80", party.public, {"trainer": trainer})
    with pytest.raises(ValueError, match="certificate"):
        make_party_server("manager", party, {}, host="0.0.0.0")


def test_a_recorded_request_cannot_be_sent_again(manager, monkeypatch):
    import http.client
    party, url, trainer, _ = manager
    sent = []
    real = http.client.HTTPConnection.request
    monkeypatch.setattr(http.client.HTTPConnection, "request",
                        lambda self, *a: sent.append(a) or real(self, *a))
    Remote("manager", "cm", url, party.public, {"trainer": trainer}).publish()
    link = http.client.HTTPConnection(*url.removeprefix("http://").split(":"))
    link.request(*sent[0])
    assert "not a fresh request" in json.loads(link.getresponse().read())["error"]
    link.close()
    assert len(party.heads()) == 2


__all__ = ["someone_trained"]


def test_parties_started_by_hand_are_joined_with_a_file(tmp_path, monkeypatch, capsys):
    """The way for real separate computers: our keys go to them, their addresses and keys come to us."""
    import sys
    monkeypatch.setitem(sys.modules, "rdatasets", None)
    data, started = tmp_path / "ours", {}
    assert cli.main(["keys", "--data", str(data)]) == 0
    keys = json.loads(capsys.readouterr().out)
    peers, places, joined = tmp_path / "peers.json", tmp_path / "places.json", tmp_path / "parties.json"
    peers.write_text(json.dumps(keys))
    try:
        for name, kind in (("data-auditor", "auditor"), ("consent-manager", "manager"),
                           *((f"hospital-{x}", "provider") for x in "abc")):
            started[name] = LocalParty(kind, name, tmp_path / f"{name}.db", peers, providers=places)
            if kind == "auditor":
                peers.write_text(json.dumps({**keys, "auditor": started[name].key}))
        parties = {n: {"url": p.url, "key": p.key} for n, p in started.items()}
        places.write_text(json.dumps(parties))
        joined.write_text(json.dumps({k: v for k, v in parties.items() if k != "hospital-b"}))
        command = ["export", "--data", str(data), "--limit", "300", "--parties", str(joined), "--out", str(tmp_path / "out")]
        assert cli.main(command) == 2 and "hospital-b" in capsys.readouterr().err
        joined.write_text(json.dumps(parties))
        assert cli.main(command) == 0
        report = verify.check(verify.load(tmp_path / "out" / "audit.json.gz"), verify.load(tmp_path / "out" / "trust.json"))
        assert report.ok and {p.name for p in (data / "health").glob("*.db")}.isdisjoint({"hospital-a.db", "consent-manager.db"})
    finally:
        for p in started.values():
            p.stop()
