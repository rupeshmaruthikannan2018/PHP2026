"""Nothing about the data, the words or the limits should need a change in the code."""

import csv
import http.client
import json
import random
import threading

import pytest
from consenttrace import bundle, cli, guess, project, settings, verify
from consenttrace.coordinator import TrainingError
from consenttrace.demo_data import EXAMPLES, SCENARIOS
from consenttrace.redact import redact
from consenttrace.scenario import DAY
from consenttrace.server import make_server


@pytest.fixture(autouse=True)
def forget():
    yield
    for name in set(SCENARIOS) - set(EXAMPLES):
        del SCENARIOS[name]


def students(path, colleges=("North College", "South College"), people=900):
    """Data unlike either example: other columns, own words for the outcome, and a value below zero."""
    rng = random.Random(3)
    with open(path, "w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["Student Name", "College", "Reach", "balance", "hours", "Shift", "essay", "Finished", "Agreed", "Consent Date",
                      "Adult", "constant"])
        for i in range(people):
            balance, hours = rng.uniform(-900, 900), rng.uniform(0, 40)
            good = rng.random() < 1 / (1 + 2.718 ** -(balance / 300 + (hours - 20) / 6))
            out.writerow([f"Student {i}", rng.choice(colleges), f"50{i:03}45{i % 1000:03}", f"{balance:.1f}", f"{hours:.0f}",
                          rng.choice(["day", "evening", "weekend"]), f"essay text number {i}", "completed" if good else "dropped",
                          "Yes", "01-06-2026", "yes", "x"])


def checked(folder, **changes):
    path = folder / "project.json"
    spec = json.loads(path.read_text(encoding="utf-8"))
    spec.update(checked=True, **changes)
    path.write_text(json.dumps(spec), encoding="utf-8")
    return project.load(folder)


def test_a_project_is_worked_out_from_any_csv(tmp_path):
    students(tmp_path / "data.csv")
    path, spec, left, _ = guess.write([tmp_path / "data.csv"], tmp_path / "p", label="Finished", by="College")
    assert spec["columns"] == {"consent": "Agreed", "consent_date": "Consent Date", "adult": "Adult"}
    assert set(spec["identity"]) == {"Reach"}  # phone numbers, known by how they look
    assert {f["name"] for f in spec["features"]} == {"balance", "hours", "Shift"}
    assert {spec["label"]["yes"], spec["label"]["no"]} == {"dropped", "completed"}
    assert {n for n, _ in left} == {"Student Name", "essay", "constant"}
    with pytest.raises(project.ProjectError, match="set checked to true"):
        project.load(path.parent)
    name = checked(path.parent, settings={"steps": 12, "parts": 2, "noise": 3.0, "consentDays": 400, "useLimits": [1, 3, 9]})
    run = cli.build(tmp_path / "w", name)
    try:
        assert run.coordinator.last_release()["auc"] > 0.6
        assert run.coordinator.contract["training"]["shards"] == 2
        assert [f["min"] < 0 for f in run.coordinator.contract["features"] if f["name"] == "balance"] == [True]
        assert verify.check(bundle.audit_bundle(run), bundle.trust_file(run)).ok
        values = {"balance": -500.0, "hours": 3, "Shift": "day", "Finished": 0}
        who = run.enrol("north-college", "en", True, values, "A B", "", True, 9)
        ends = run.manager.history(who)[-1]["permission"]["expiresAt"]
        assert 399 * DAY < ends - run.clock() < 401 * DAY
        with pytest.raises(Exception, match="listed limits"):
            run.enrol("north-college", "en", True, values, "A B", "", True, 5)
    finally:
        run.close()
    # Changed settings are changed terms, so they need a new name.
    checked(path.parent, settings={"steps": 12, "consentDays": 30})
    with pytest.raises(Exception, match="changed after"):
        cli.build(tmp_path / "w", name)
    with pytest.raises(project.ProjectError, match="still live"):  # every consent ran out long ago
        cli.build(tmp_path / "w2", name)


def test_the_guess_asks_or_explains_when_it_cannot_tell(tmp_path):
    students(tmp_path / "data.csv")
    with pytest.raises(project.ProjectError, match="--by: College, Shift"):
        guess.propose([tmp_path / "data.csv"], label="Finished")
    answers = iter(["1"])
    spec, split, _ = guess.propose([tmp_path / "data.csv"], ask=lambda _: next(answers))
    assert spec["label"]["name"] == "Finished" and set(split) == {"north-college", "south-college"}
    (tmp_path / "bare.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(project.ProjectError, match="who agreed"):
        guess.propose([tmp_path / "bare.csv"])


def test_numbers_row_ids_and_empty_words_are_understood(tmp_path):
    rng = random.Random(5)
    for name in ("a", "b"):
        with open(tmp_path / f"{name}.csv", "w", newline="", encoding="utf-8") as f:
            out = csv.writer(f)
            out.writerow(["row", "income", "score", "paid", "consent", "consent_date"])
            for i in range(200):
                income = rng.randint(100_000, 900_000)
                out.writerow([i + 1, f"₹{income // 1000},{income % 1000:03}", rng.choice(["NA", f"{rng.random() * 9e4:.7f}"]),
                              rng.randint(0, 1), "yes", "2026-12-01"])
    files = [tmp_path / "a.csv", tmp_path / "b.csv"]
    spec, _, left = guess.propose(files)
    assert [f["name"] for f in spec["features"]] == ["income", "score"] and spec["identity"] == []
    assert spec["missing"] == ["NA"] and [n for n, _ in left] == ["row"]
    assert spec["features"][0]["max"] in (900_000, 1_000_000)
    assert [project.number(t) for t in ("₹1,20,000", "1,200.5", "-3", "1,2", "inf", "x")] == [120000, 1200.5, -3, None, None, None]


def test_settings_are_checked():
    for bad, why in (({"stepz": 1}, "no setting"), ({"sealDays": 30}, "365"), ({"answerWithinDays": 120}, "90"),
                     ({"useLimits": [5, 2]}, "smallest first"), ({"parts": True}, "whole number"), ({"model": []}, "logistic")):
        with pytest.raises(settings.SettingError, match=why):
            settings.check(bad)
    settings.check({"sealDays": 0, "model": "network", "privacyLimit": 2.5})


def test_a_project_can_mask_its_own_kind_of_number():
    masks = [{"name": "WARD_NUMBER", "pattern": r"W-\d+"}]
    assert redact("Bed W-77 today", {}, masks) == ("Bed [WARD_NUMBER] today", {"WARD_NUMBER": 1})


def test_the_checker_works_out_a_networks_answer_too(make_run):
    from consenttrace.scenario import NETWORK
    run = make_run(overrides={**NETWORK, "training": {**NETWORK["training"], "shards": 2, "rounds": 6}})
    answer = run.coordinator.answer({"age": 61, "kappa": 3.5, "mgus": 1})
    assert verify.check_answer(answer, bundle.audit_bundle(run), bundle.trust_file(run)).ok


def test_answers_are_signed_traceable_and_stop_with_the_consents(make_run):
    run = make_run()
    values = {"age": 80, "sex": "F", "kappa": 2.0, "lambda": 1.0, "creatinine": None, "mgus": 0}
    answer = run.coordinator.answer(values)
    evidence, trust = bundle.audit_bundle(run), bundle.trust_file(run)
    assert 0 < answer["score"] < 1 and verify.check_answer(answer, evidence, trust).ok
    signer = run.coordinator.signer
    for forged in ({**answer, "score": 0.99}, signer.sign({**answer, "score": 0.0123}), signer.sign({**answer, "release": 1}),
                   signer.sign({**answer, "models": {"0": "00"}}), signer.sign({**answer, "models": {}}), {}):
        assert not verify.check_answer(forged, evidence, trust).ok
    with pytest.raises(TrainingError, match="age"):
        run.coordinator.answer({**values, "age": "old"})
    # When every part rests on somebody who left, there is no answer.
    gone = []
    for shard, done in run.coordinator.lineage().items():
        leaves = [x for p in run.providers for x in p.leaves(f"{shard}/1/{done[1]['gen']}")]
        gone.append(leaves[0]["consentId"])
    run.withdraw(gone)
    with pytest.raises(TrainingError, match="no model"):
        run.coordinator.answer(values)


@pytest.fixture
def site(make_run):
    run = make_run()
    server, url = make_server({"health": run}, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, key=url.split("#")[1], body=None):
        link = http.client.HTTPConnection("127.0.0.1", server.server_address[1])
        link.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body), {"X-Token": key})
        reply = link.getresponse()
        out = reply.status, json.loads(reply.read())
        link.close()
        return out
    yield run, call
    server.shutdown()
    server.server_close()


def test_colleagues_reach_only_what_their_job_needs(site):
    run, call = site
    who = run.providers[0].consent_ids()[0]
    helper = call("/api/staff", body={"name": "Asha", "role": "support"})[1]["token"]
    checker = call("/api/staff", body={"name": "Ravi", "role": "reviewer"})[1]["token"]
    assert call("/api/staff", body={"name": "asha", "role": "support"})[0] == 409
    assert call("/api/staff", body={"name": "Z", "role": "operator"})[0] == 409
    assert call(f"/api/person?id={who}", helper)[0] == 200 and call(f"/api/person?id={who}", checker)[0] == 403
    assert call("/api/check", checker, {})[1]["ok"] and call("/api/check", helper, {})[0] == 403
    for key in (helper, checker):
        assert call("/api/state", key)[1]["role"] in ("support", "reviewer")
        for path, body in (("/api/rebuild", {}), ("/api/staff", {"name": "x", "role": "support"}), ("/api/system", {"name": "x"}),
                           ("/api/lawful", {"id": who}), ("/api/try", {}), ("/api/predict", {"values": {}}), ("/api/breach", {})):
            assert call(path, key, body)[0] == 403
    seen = call("/api/duties", helper)[1]
    assert seen["visits"] == seen["staff"] == [] and call("/api/duties", checker)[0] == 403
    duties = call("/api/duties")[1]
    assert ("Asha", "opened the record") in [(v["who"], v["what"]) for v in duties["visits"]]
    assert helper not in json.dumps(duties) + json.dumps(run.desk.store.all("staff"))
    call("/api/staff-remove", body={"id": next(s["id"] for s in duties["staff"] if s["name"] == "Asha")})
    assert call("/api/state", helper)[0] == 401


def test_a_system_asks_the_model_only_if_allowed(site):
    _, call = site
    values = {"values": {"age": 70, "sex": "M"}}
    plain = call("/api/system", body={"name": "A"})[1]["key"]
    allowed = call("/api/system", body={"name": "B", "answers": True})[1]["key"]
    assert call("/api/predict", plain, values)[0] == 409
    assert call("/api/predict", allowed, values)[1]["type"] == "Answer"
    assert call("/api/predict", allowed, {"values": {"age": {}}})[0] in (400, 409)


def test_systems_hear_what_people_should_be_told(site):
    run, call = site
    key = call("/api/system", body={"name": "SMS gateway"})[1]["key"]
    run.housekeep()
    run.housekeep()  # each only once
    events = call("/api/events", key)[1]["events"]
    soon = run.ending()
    assert soon and sorted(e["consentId"] for e in events if e["kind"] == "ending") == sorted(soon)[:200]
    who = run.providers[1].consent_ids()[0]
    asked = run.request("grievance", who, "help")
    call("/api/answer", body={"id": asked["id"], "text": "done"})
    facts = dict.fromkeys(("nature", "extent", "place", "consequences", "measures", "advice"), "x")
    breach = call("/api/breach", body={"provider": run.providers[1].name, "facts": facts})[1]["id"]
    for _ in range(2):
        call("/api/duty", body={"id": breach, "duty": "people"})
    told = [e for e in run.systems.store.all("event").values()]
    assert [e["consentId"] for e in told if e["kind"] == "answered"] == [who]
    assert sum(e["kind"] == "breach" for e in told) == len(run.providers[1].consent_ids())
