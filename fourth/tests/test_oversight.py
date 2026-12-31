"""A second person's approval, colleagues' links with an end and a second step, and new keys."""

import base64
import copy
import json
import os
import threading
import urllib.error
import urllib.request

import pytest
from conftest import someone_trained
from consenttrace import bundle, cli, verify
from consenttrace.coordinator import TrainingError
from consenttrace.crypto import digest
from consenttrace.policy import PolicyError
from consenttrace.scenario import DAY, Run
from consenttrace.server import make_server
from consenttrace.staff import StaffError, totp
from consenttrace.store import PASSWORD, Locked, Store

VALUES = {"age": 60, "sex": "F", "kappa": 1.0, "lambda": 1.0, "creatinine": 1.0, "mgus": 0}


@pytest.fixture
def web():
    made = []

    def start(run):
        server, url = make_server({"health": run}, 0, "secret")
        threading.Thread(target=server.serve_forever, daemon=True).start()
        made.append(server)

        def call(path, body=None, token="secret", sitting=""):
            request = urllib.request.Request(url.split("/#")[0] + path + ("" if "?" in path else "?run=health"),
                                             None if body is None else json.dumps(body).encode(), {"X-Token": token, "X-Sitting": sitting})
            try:
                with urllib.request.urlopen(request) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())
        return call

    yield start
    for server in made:
        server.shutdown()
        server.server_close()


def decide_fields(call):
    for f in call("/api/policy")[1]["fields"]:
        assert call("/api/policy", {"field": f["name"], "class": "health"})[0] == 200
    return call("/api/policy")[1]


def test_a_model_waits_until_a_colleague_approves_exactly_this_one(make_run, web):
    run = make_run(overrides={"release": {"approval": True}})
    call = web(run)
    asha = call("/api/staff", {"name": "Asha", "role": "reviewer"})[1]["token"]
    helper = call("/api/staff", {"name": "Bo", "role": "support"})[1]["token"]
    assert call("/api/predict", {"values": VALUES})[0] == 409
    waiting = call("/api/state")[1]["approval"]["waiting"]
    yes = {"release": waiting["hash"], "reason": "checked the evidence and the groups"}
    assert "Rules page" in call("/api/release-approve", yes, asha)[1]["error"]  # the fields come first
    policy = call("/api/policy")[1]
    assert "still open" in call("/api/policy-approve", {"version": policy["version"], "reason": "all fine to me"}, asha)[1]["error"]
    now = decide_fields(call)
    assert now["version"] != policy["version"]
    ok = {"version": now["version"], "reason": "compared with the notice"}
    assert "changed after" in call("/api/policy-approve", {**ok, "version": policy["version"]}, asha)[1]["error"]
    assert "reviewer link" in call("/api/policy-approve", ok)[1]["error"]  # the operator, even when claiming a name
    assert call("/api/policy-approve", {**ok, "who": {"id": "x", "name": "Asha"}})[0] == 409
    assert call("/api/policy-approve", ok, helper)[0] == 403 and call("/api/policy", {"field": "age"}, asha)[0] == 403
    assert "few words" in call("/api/policy-approve", {**ok, "reason": "ok"}, asha)[1]["error"]
    assert call("/api/policy-approve", ok, asha)[1]["approval"]["by"] == "Asha"
    assert call("/api/release-approve", yes)[0] == 409 and call("/api/release-approve", {**yes, "release": "0" * 64}, asha)[0] == 409
    assert call("/api/release-approve", yes, asha)[0] == 200
    status, answer = call("/api/predict", {"values": VALUES})
    assert status == 200 and call("/api/state")[1]["approval"]["last"]["by"] == "Asha"
    evidence, trust = bundle.audit_bundle(run), bundle.trust_file(run)
    assert verify.check(evidence, trust).ok and verify.check_answer(answer, evidence, trust).ok
    assert "Asha" not in json.dumps(evidence)
    # A yes does not carry over to the next model, and the first part stays usable meanwhile only if approved.
    _, _, who = someone_trained(run)
    run.withdraw([who])
    assert run.coordinator.model()  # the other part belongs to the approved model
    run.rebuild()
    with pytest.raises(TrainingError, match="approve"):
        run.coordinator.model()


def test_the_checker_wants_an_approval_that_fits(make_run):
    run = make_run(overrides={"release": {"approval": True}})
    co = run.coordinator
    early = co.signer.sign({"type": "Answer", "contract": bundle.trust_file(run)["contract"], "release": co.last_release()["index"],
                            "models": dict(co.last_release()["models"]), "values": VALUES, "score": 0.5, "at": run.clock()})
    report = verify.check_answer(early, bundle.audit_bundle(run), bundle.trust_file(run))
    assert any("had not been approved" in p for c in report.checks for p in c["problems"])
    co._append({"type": "Approval", "release": co.last_release()["index"], "releaseHash": "0" * 64, "rules": "x", "by": "y"})
    assert co.unapproved()
    report = verify.check(bundle.audit_bundle(run), bundle.trust_file(run))
    assert any("is not for a release" in p for c in report.checks for p in c["problems"])


def test_who_changed_the_fields_cannot_approve_them(make_run):
    run = make_run(train=False)
    for f in run.policy.current()["fields"]:
        run.policy.change(f["name"], "ordinary", "", "Asha")
    version = run.policy.current()["version"]
    with pytest.raises(PolicyError, match="cannot approve"):
        run.policy.approve(version, "looks right to me", {"id": "1", "name": "Asha"})
    run.policy.change("age", "identity", "", "Asha")
    with pytest.raises(PolicyError, match="must not learn"):
        run.policy.approve(run.policy.current()["version"], "looks right to me", {"id": "2", "name": "Ravi"})
    run.policy.change("age", "ordinary", "May we use it for people over 90?", "Asha")
    assert "over 90" in run.policy.current()["open"][0]
    run.policy.change("age", "ordinary", "", "Asha")
    assert run.policy.current()["version"] == version  # the same content is the same version
    with pytest.raises(PolicyError):
        run.policy.change("nope", "ordinary", "", "Asha")


def test_a_link_ends_and_can_ask_for_a_code(make_run, web):
    run = make_run()
    call = web(run)
    assert totp(base64.b32encode(b"12345678901234567890").decode(), 1111111109 // 30) == "081804"  # RFC 6238, appendix B
    week = call("/api/staff", {"name": "Bo", "role": "support", "days": 7})[1]["token"]
    made = call("/api/staff", {"name": "Asha", "role": "reviewer", "second": True})[1]
    assert call("/api/staff", {"name": "C", "role": "support", "days": 9999})[0] == 409
    assert call("/api/state", None, week)[0] == 200
    status, said = call("/api/state", None, made["token"])
    assert status == 401 and said["code"]
    code = totp(made["second"], int(run.test_clock.now // 30))
    sitting = call("/api/code", {"code": code[:3] + " " + code[3:]}, made["token"])[1]["sitting"]
    assert call("/api/state", None, made["token"], sitting)[0] == 200
    assert call("/api/state", None, made["token"], "made up")[0] == 401
    assert call("/api/code", {"code": code}, made["token"])[0] == 409  # each code counts once
    for _ in range(4):
        assert call("/api/code", {"code": "000000"}, made["token"])[0] == 409
    run.test_clock.now += 60
    good = totp(made["second"], int(run.test_clock.now // 30))
    assert "too many" in call("/api/code", {"code": good}, made["token"])[1]["error"]
    run.test_clock.now += 901
    good = totp(made["second"], int(run.test_clock.now // 30))
    assert call("/api/code", {"code": good}, made["token"])[0] == 200
    run.test_clock.now += DAY
    assert call("/api/state", None, made["token"], sitting)[0] == 401  # asked again the next day
    run.test_clock.now += 7 * DAY
    assert call("/api/state", None, week)[0] == 401
    shown = call("/api/duties")[1]["staff"]
    assert [s["over"] for s in shown] == [True, False] and made["second"] not in json.dumps(shown)
    old = {**run.staff.store.get("staff", shown[0]["id"])}
    del old["until"], old["second"]  # as an earlier version saved it
    run.staff.store.put("staff", old["id"], old)
    assert call("/api/state", None, week)[0] == 200


def test_a_system_gets_a_new_key_without_a_gap(make_run, web):
    run = make_run()
    call = web(run)
    first = call("/api/system", {"name": "Hospital"})[1]
    second = call("/api/system-key", {"id": first["id"]})[1]
    assert first["key"] != second["key"]
    for key in (first["key"], second["key"]):
        assert call("/api/events", None, key)[0] == 200
    run.test_clock.now += 2 * DAY
    assert call("/api/events", None, first["key"])[0] == 401 and call("/api/events", None, second["key"])[0] == 200
    assert call("/api/system-key", {"id": "nope"})[0] == 409


def test_new_keys_for_stored_data(make_run, monkeypatch, tmp_path, capsys):
    run = make_run()
    provider, unit, _ = someone_trained(run)
    record, before = provider.record_of(unit), provider.store.get("vault", unit)
    folder, clock = run.folder.parent, run.test_clock
    assert cli.main(["rekey", "--data", str(folder)]) == 2  # refuses while the program runs
    run.close()
    assert cli.main(["rekey", "--data", str(folder)]) == 0
    monkeypatch.setenv(PASSWORD, "")
    monkeypatch.setenv("CONSENTTRACE_NEW_LOCK", "first password")
    assert cli.main(["rekey", "--lock", "--data", str(folder)]) == 0
    monkeypatch.setenv(PASSWORD, "first password")
    monkeypatch.setenv("CONSENTTRACE_NEW_LOCK", "second password")
    real, seen = Store.relock, []

    def stops_half_way(self, password):
        if len(seen) == 3:
            raise OSError("power cut")
        seen.append(self.path)
        real(self, password)

    monkeypatch.setattr(Store, "relock", stops_half_way)
    with pytest.raises(OSError, match="power cut"):
        cli.main(["rekey", "--lock", "--data", str(folder)])
    monkeypatch.setattr(Store, "relock", real)
    assert cli.main(["rekey", "--lock", "--data", str(folder)]) == 0  # goes on where it stopped
    with pytest.raises(Locked):
        Store(run.folder / "consumer.db", "first password")
    monkeypatch.setenv(PASSWORD, "second password")
    again = Run(folder, "health", clock)
    try:
        row = next(p for p in again.providers if p.name == provider.name)
        assert row.record_of(unit) == record and row.store.get("vault", unit)["key"] != before["key"]
        assert verify.check(bundle.audit_bundle(again), bundle.trust_file(again)).ok
    finally:
        again.close()
    raw = b"".join(p.read_bytes() for p in run.folder.glob("*.db"))
    assert unit.encode() in raw and b"consentId" not in raw
    assert "Old backups" in capsys.readouterr().out
    assert cli.main(["rekey", "--data", str(tmp_path / "none")]) == 2


def test_logs_are_kept_as_long_as_the_contract_says(make_run):
    run = make_run(overrides={"retention": {"days": 365, "logDays": 800, "basis": "x"}})
    run.desk.note_visit("Asha", "opened the record")
    run.test_clock.now += 500 * DAY
    run.housekeep()
    assert run.desk.visits()
    run.test_clock.now += 400 * DAY
    run.housekeep()
    assert not run.desk.visits()


def test_an_older_contract_has_no_word_on_approval(make_run):
    run = make_run()
    co = run.coordinator
    co.contract = {k: v for k, v in copy.deepcopy(co.contract).items() if k != "release"}
    assert co.unapproved() is None and digest(co.last_release()) and os.path.isdir(run.folder)
