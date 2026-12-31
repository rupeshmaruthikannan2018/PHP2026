"""What must hold after a withdrawal, whatever goes wrong around it."""

import copy
import threading

import pytest
from conftest import someone_trained
from consenttrace import backup, bundle, cli, verify
from consenttrace.client import ConsentCheck, ConsentProblem
from consenttrace.coordinator import Offline, TrainingError
from consenttrace.scenario import DAY, NotPossible, Run
from consenttrace.server import make_server

PASSWORD = "a long password"


def test_a_record_is_sealed_when_its_provider_comes_back(make_run):
    run = make_run()
    run.housekeep()
    provider, unit, who = someone_trained(run)
    real, provider.erase_ended = provider.erase_ended, lambda *a: (_ for _ in ()).throw(Offline("away"))
    with pytest.raises(TrainingError, match="offline"):
        run.withdraw([who])
    assert run.trace(who)["custody"]["state"] == "in use" and run.owed()["records"] == 1
    provider.erase_ended = real
    run.housekeep()  # nobody has to press anything
    assert run.trace(who)["custody"]["state"] == "sealed" and run.owed()["records"] == 0


def test_the_trace_says_what_is_done_and_what_is_owed(make_run):
    run = make_run()
    system = run.connect_system("Hospital")["id"]
    run.systems.confirm(system, [e["id"] for e in run.systems.waiting(system)])
    _, _, who = someone_trained(run)
    assert run.trace(who) is None
    run.withdraw([who])
    found = run.trace(who)
    assert found["stopped"] and not found["rebuilt"] and found["systems"] == [{"name": "Hospital", "state": "waiting"}]
    run.test_clock.now += 4 * DAY
    assert run.trace(who)["systems"][0]["state"] == "failed" and run.owed()["failed"] == ["Hospital"]
    events = [e["id"] for e in run.systems.waiting(system)]
    run.systems.confirm(system, events)
    assert run.trace(who)["systems"][0]["state"] == "told"
    run.systems.confirm(system, events, stopped=True)
    run.rebuild()
    found = run.trace(who)
    assert found["rebuilt"] and found["systems"][0]["state"] == "stopped" and run.access(who)["trace"] == found


def test_a_late_system_hears_of_earlier_withdrawals_and_can_compare_its_list(make_run):
    run = make_run()
    _, _, who = someone_trained(run)
    run.withdraw([who])
    late = run.connect_system("Late")["id"]
    assert who in {e["consentId"] for e in run.systems.waiting(late)}
    fine = next(c for c in run.providers[0].consent_ids(True) if run.consent_status(c)["live"])
    assert run.stop_list([who, fine, "no-such"]) == {who: "withdrawn", "no-such": "unknown"}


def test_a_withdrawal_counts_while_a_rebuild_runs(make_run):
    run = make_run(people=900, overrides={"training": {"shards": 2, "rounds": 30}, "privacy": {"epsilonCap": 9.0}})
    first, second = someone_trained(run, 0)[2], someone_trained(run, 1)[2]
    run.withdraw([first])
    started, real = threading.Event(), run.providers[0].contribute
    done = threading.Event()

    def slow(*args):
        started.set()
        done.wait(10)
        return real(*args)

    run.providers[0].contribute = slow
    work = threading.Thread(target=run.rebuild)
    work.start()
    started.wait(10)
    run.note_withdrawal([second])  # does not wait for the rebuild
    assert run.manager.revoked_at(second) and work.is_alive()
    done.set()
    work.join(60)
    run.housekeep()
    assert not run.coordinator.blockers() and run.coordinator.model()
    report = verify.check(bundle.audit_bundle(run), bundle.trust_file(run))
    assert report.ok, [p for c in report.checks for p in c["problems"]][:3]


@pytest.fixture
def many_end_soon(monkeypatch):
    """One in five consents of the invented people ends within days."""
    monkeypatch.setattr(Run, "_demo_choices", lambda self, rng, now: (
        {"expires_at": now + rng.randint(5, 25) * DAY} if rng.random() < 0.2 else {}))


def test_a_consent_that_ran_out_is_not_in_a_new_release(make_run, many_end_soon):
    run = make_run()
    used = {leaf["consentId"] for s, done in run.coordinator.lineage().items() for r, e in done.items()
            for p in run.providers for leaf in p.leaves(f"{s}/{r}/{e['gen']}")}
    soon = min(run.manager.artefacts(list(used)).values(), key=lambda a: a["permission"]["expiresAt"])
    run.test_clock.now = soon["permission"]["expiresAt"] + 100
    run.housekeep()
    assert len(run.coordinator.model()) == 2 and run.coordinator.lapsed()  # the model in use may stay
    bad = copy.deepcopy(run.coordinator.log[-1])
    other = next(c for c in used if run.consent_status(c)["live"])
    run.withdraw([other])
    run.rebuild()
    assert not run.coordinator.lapsed() and run.coordinator.last_release()["index"] > bad["index"]
    assert verify.check(bundle.audit_bundle(run), bundle.trust_file(run)).ok


def test_the_checker_sees_an_ended_consent_in_a_release(make_run, many_end_soon):
    run = make_run()
    soon = min((a for p in run.providers for a in run.manager.artefacts(p.consent_ids(True)).values()),
               key=lambda a: a["permission"]["expiresAt"])
    run.coordinator.lapsed = dict  # a builder that does not look
    run.test_clock.now = soon["permission"]["expiresAt"] + 30 * DAY
    run.coordinator._append({"type": "Pause", "shards": [0, 1], "headSeq": 0}, served={})
    run.coordinator.release()
    report = verify.check(bundle.audit_bundle(run), bundle.trust_file(run))
    assert any("had run out" in p for c in report.checks for p in c["problems"])


def test_old_evidence_is_dated_and_can_be_refused(make_run, tmp_path, capsys):
    run = make_run()
    evidence, trust = copy.deepcopy(bundle.audit_bundle(run)), bundle.trust_file(run)
    now = run.test_clock.now
    assert verify.check(evidence, trust, 7, now).ok
    late = verify.check(evidence, trust, 7, now + 400 * DAY)
    assert not late.ok and "400 days old" in late.checks[-1]["problems"][0]
    shown = verify.check(evidence, trust).as_dict()
    assert abs(shown["asOf"] - now) < 600 and shown["pinned"] and len(shown["notChecked"]) >= 4
    assert not verify.check(evidence).pinned
    receipt = bundle.personal_receipt(run, someone_trained(run)[2])
    assert verify.check(receipt, trust, 1, now).ok and not verify.check(receipt, trust, 1, now + 3 * DAY).ok
    bundle.write(tmp_path / "a.gz", evidence)
    verify.main([str(tmp_path / "a.gz"), "--max-age", "7"])
    said = capsys.readouterr().out
    assert "days ago" in said and "Not checked" in said and "lawyer" in said


def test_scoring_is_listed_and_checked(make_run):
    run = make_run()
    provider = run.providers[0]
    data = provider._load()
    i = next(i for i, held in enumerate(data["holdout"]) if held)
    unit = data["units"][i]
    who = provider.current_consent(unit)
    receipt = bundle.personal_receipt(run, who)
    assert [u["step"].split("/")[0] for u in receipt["uses"]] == ["scoring"] and receipt["abandoned"] == []
    assert verify.check(receipt, bundle.trust_file(run)).ok
    head = run.fresh_list()
    before = provider.evaluate([[0.0] * 8], "scoring/x", *head)[0]["all"][1] if len(data["x"][0]) == 8 else None
    run.manager.revoke([who])  # and nobody has reacted yet
    models = list(run.coordinator.store.get("served", "models").values())
    scores, signed = provider.evaluate(models, "scoring/y", *run.manager.latest())
    assert unit not in {leaf["unit"] for leaf in provider.leaves("scoring/y")} and signed["type"] == "ScoreReceipt"
    assert before is None or scores["all"][1] == before - 1
    evidence = copy.deepcopy(bundle.audit_bundle(run))
    entry = next(e for e in evidence["log"] if e["type"] == "Release")
    step = entry["scoring"][0]["step"]
    evidence["batches"][provider.name][step] = evidence["batches"][provider.name][step][1:]
    report = verify.check(evidence, bundle.trust_file(run))
    assert any("scoring" in p for c in report.checks for p in c["problems"])


def test_text_in_a_field_for_a_number_or_a_choice_is_refused(make_run):
    run = make_run(train=False)
    provider, contract = run.providers[0], run.coordinator.contract
    fine = {"age": 50, "sex": "F", "kappa": 1.0, "lambda": 1.0, "mgus": 0, "death": 1}
    for change in ({"sex": "Ramesh Kumar 9876543210"}, {"age": "lives at MG Road"}, {"age": float("nan")}, {"mgus": [1]}):
        consent = run.manager.issue_many([{
            "provider": provider.name, "consumer": contract["consumer"]["id"], "principal": f"p{len(str(change))}", "purpose": "AITRAIN",
            "fields": contract["consentFields"], "created_at": run.clock() - 10, "expires_at": run.clock() + DAY,
            "notice": run.manager.add_notice(run.notice(provider.name, "en"))}])[0]
        report = provider.ingest([{"identity": {"name": "Z"}, "record": {**fine, **change}, "note": "", "consent": consent}],
                                 *run.fresh_list())
        assert provider.record_of(consent["principal"]["ref"]) is None
    assert report["refused"]["bad value"] == 4


def restored(run, tmp_path, *more):
    for store in run.stores.values():
        store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    run.hold.release()
    backup.save(run.folder.parent, ["health"], tmp_path / "b", PASSWORD)
    return tmp_path / "b", tmp_path / "back"


def test_a_restored_project_waits_for_later_withdrawals(make_run, tmp_path, monkeypatch, capsys):
    run = make_run()
    _, _, who = someone_trained(run)
    file, target = restored(run, tmp_path)
    run.withdraw([who])
    beside = run.folder.parent / "health.withdrawals.json"
    monkeypatch.setenv("CONSENTTRACE_PASSWORD", PASSWORD)
    assert cli.main(["restore", str(file), "--data", str(target), "--withdrawals", str(beside)]) == 0
    assert "on hold" in capsys.readouterr().out
    again = Run(target, "health", run.test_clock)
    try:
        for use in (again.coordinator.model, again.coordinator.release, lambda: again.elsewhere.clear([who])):
            with pytest.raises(Exception, match="restored from a backup"):
                use()
        again.housekeep()  # finds the list next to it
        assert not again.consent_status(who)["live"] and again.held["listAt"]
        with pytest.raises(TrainingError, match="restored"):
            again.coordinator.model()  # still held until a person answers for it
        with pytest.raises(NotPossible, match="how you know"):
            again.release_hold(" ")
        with pytest.raises(NotPossible, match="not the list"):
            again.catch_up(beside.read_text(encoding="utf-8").replace(who, "0" * 32))
        again.release_hold("The old computer was off since the backup")
        again.rebuild()
        assert again.coordinator.model() and not again.coordinator.blockers()
        assert verify.check(bundle.audit_bundle(again), bundle.trust_file(again)).ok
        with pytest.raises(NotPossible, match="not on hold"):
            again.release_hold("x")
    finally:
        again.close()


def test_a_swapped_model_file_and_a_held_project_stop_your_own_code(make_run, tmp_path):
    run = make_run()
    server, url = make_server({"health": run}, 0, "secret")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        check = ConsentCheck(url.split("/#")[0], run.connect_system("trainer", trains=True)["key"])
        ids = [c for c in run.providers[0].consent_ids(True) if run.manager.history(c)[-1]["permission"]["maxUses"] is None][:30]
        keep, clearance = check.clear(ids)
        good, other = tmp_path / "m.bin", tmp_path / "n.bin"
        good.write_bytes(b"one")
        other.write_bytes(b"two")
        check.register("m", clearance, good)
        assert check.current("m", good)["current"]
        with pytest.raises(ConsentProblem, match="not the file"):
            check.current("m", other)
        gone = run.manager.withdrawn_ids()[0]
        assert check.must_stop([gone, ids[0]]) == {gone: "withdrawn"}
        run.coordinator.store.put("meta", "held", {"at": 0, "listAt": None})
        with pytest.raises(ConsentProblem, match="restored"):
            check.current("m", good)
    finally:
        server.shutdown()
        server.server_close()


def test_projects_from_before_these_rules_still_open(make_run):
    """Older contracts have no word on ended consents, and older releases have no scoring receipts."""
    run = make_run()
    evidence = copy.deepcopy(bundle.audit_bundle(run))
    assert evidence["contract"]["consent"].pop("afterExpiry") == "leave"
    evidence["log"][-1].pop("scoring", None)
    report = verify.check(evidence, None)
    assert not any("scoring receipts" in p or "run out" in p for c in report.checks for p in c["problems"])
