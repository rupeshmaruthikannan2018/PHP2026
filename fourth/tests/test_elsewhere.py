"""Models trained in other tools, links for everybody at once, and the attack on our own model."""

import copy
import threading

import numpy as np
import pytest

from consenttrace import bundle, cli, project, verify
from consenttrace.client import ConsentCheck, ConsentProblem
from consenttrace.crypto import Signer
from consenttrace.demo_data import EXAMPLES, SCENARIOS
from consenttrace.project import ProjectError, Upload
from consenttrace.provider import auc
from consenttrace.scenario import DAY
from consenttrace.server import make_server


@pytest.fixture(autouse=True)
def forget():
    yield
    for name in set(SCENARIOS) - set(EXAMPLES):
        del SCENARIOS[name]


@pytest.fixture
def own(tmp_path):
    """The template project, with the two clinics' own numbers for people."""
    folder = project.template(tmp_path / "p", people=400)
    run = cli.build(tmp_path / "w", project.load(folder))
    yield run, (folder / "clinic-a.csv").read_text(encoding="utf-8")
    run.close()


def serving(run):
    server, url = make_server({run.scenario: run}, 0, "secret")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, url.split("/#")[0]


def free(run, provider=0):
    """Consents without a limit on training steps."""
    ids = run.providers[provider].consent_ids()
    return [c for c, a in run.manager.artefacts(ids).items() if a["permission"]["maxUses"] is None and c not in run.manager.withdrawn_ids()]


def test_a_file_is_checked_cleaned_and_proved(own):
    run, text = own
    numbers = {n: c for n, (c, let_in) in run.numbers("clinic-a").items() if let_in}
    limited = {c for c, a in run.manager.artefacts(list(numbers.values())).items() if a["permission"]["maxUses"]}
    lines = text.splitlines()
    fine = [i for i, line in enumerate(lines[1:], 1) if numbers.get(line.split(",")[0].lower()) not in (None, *limited)]
    run.withdraw([numbers[lines[fine[0]].split(",")[0].lower()]])
    file = Upload("train.csv", "\n".join([*lines, lines[fine[1]], lines[1].replace("A-00001", "A-99999")]))
    out = run.elsewhere.clear_file(file, "clinic-a")
    assert out["asked"] == 402 and len(out["keep"]) == len(fine) - 1
    assert out["why"]["withdrawn"] == out["why"]["twice"] == 1 and out["why"]["limit"] == len(limited)
    assert out["why"]["unknown"] >= 1 and sum(out["why"].values()) == 402 - len(out["keep"])
    assert "name" in out["notCovered"] and "Person" not in out["clean"]  # nobody agreed to use their name
    assert out["clean"].splitlines()[0] == "person_id,age,sex,bmi,sugar,diabetes"
    assert len(out["clean"].splitlines()) == len(out["keep"]) + 1

    proof, trust = run.elsewhere.evidence(out["clearance"]["id"]), bundle.trust_file(run)
    assert verify.check(proof, trust).ok
    trainer, stranger = run.coordinator.signer, Signer()
    unsigned = {k: v for k, v in out["clearance"].items() if k != "sig"}
    gone = run.manager.artefact(run.manager.withdrawn_ids()[0])
    ids = [c["consentId"] for c in proof["consents"]]
    for change in ({"consents": proof["consents"][1:]}, {"consents": [*proof["consents"], proof["consents"][0]]},
                   {"clearance": {**out["clearance"], "people": 5}}, {"clearance": stranger.sign(unsigned)},
                   {"clearance": trainer.sign({**unsigned, "at": unsigned["at"] + 4000})},
                   {"clearance": trainer.sign({**unsigned, "at": unsigned["at"] + 800 * DAY})},
                   {"clearance": trainer.sign({**unsigned, "fields": ["religion"]})},
                   {"clearance": trainer.sign({**unsigned, "people": len(ids) + 1, "consents": verify.digest(sorted([*ids, gone["consentId"]]))}),
                    "consents": [*proof["consents"], gone]}):
        assert not verify.check({**copy.deepcopy(proof), **change}, trust).ok, change.keys()


def test_a_model_is_watched_until_it_is_trained_again(make_run):
    run = make_run()
    ids, other = free(run), run.elsewhere
    first = other.clear(ids[:50], fields=["age"])
    model = other.register("Risk model", first["clearance"]["id"], file_hash="ab" * 32)
    assert model["current"] and model["people"] == 50 and other.listing()[0]["gone"] == 0
    run.withdraw([ids[60]])  # not in it
    assert other.named("risk MODEL")["current"]
    new = run.renew(ids[4], "en")  # renewed, then withdrawn under the new number
    assert other.named("Risk model")["current"]
    run.withdraw([new])
    state = other.named("Risk model")
    assert not state["current"] and state["gone"] == 1 and not state["late"] and 29 * DAY < state["due"] - run.clock() < 31 * DAY
    run.test_clock.now += 31 * DAY
    assert other.named("Risk model")["late"]
    again = other.clear(ids[:50])
    assert again["why"] == {"withdrawn": 1}
    other.register("risk model", again["clearance"]["id"])
    listed = other.listing()
    assert [m["current"] for m in listed] == [True, False] and listed[1]["retiredAt"]
    other.retire(listed[0]["id"])
    with pytest.raises(ProjectError, match="no such model"):
        other.named("Risk model")
    with pytest.raises(ProjectError, match="no such model"):
        other.retire(listed[0]["id"])


def test_a_model_that_already_exists_shows_who_never_agreed(make_run):
    run = make_run()
    out = run.elsewhere.clear([*free(run)[:20], "nobody-1", "nobody-2"])
    model = run.elsewhere.register("old model", out["clearance"]["id"], whole=True)
    assert model["people"] == 22 and model["without"] == 2 and not model["current"]


def test_ended_consents_and_bad_input(make_run):
    run = make_run()
    ids, other = free(run), run.elsewhere
    for bad, why in (((["x"], "nowhere"), "not an organisation"), (([],), "between 1")):
        with pytest.raises(ProjectError, match=why):
            other.clear(*bad)
    nobody = other.clear(["x"])
    with pytest.raises(ProjectError, match="nobody in this file"):
        other.register("m", nobody["clearance"]["id"])
    for args, why in ((("", nobody["clearance"]["id"]), "name"), (("m", "nope"), "again"), (("m", nobody["clearance"]["id"], True, "xyz"), "SHA-256")):
        with pytest.raises(ProjectError, match=why):
            other.register(*args)
    for text, why in (("a,b\n1,2\n", "column person_id"), ("person_id\n5\n", "whose numbers"), ("consent_id\n", "no rows")):
        with pytest.raises(ProjectError, match=why):
            other.clear_file(Upload("f.csv", text))
    run.test_clock.now += 800 * DAY
    assert other.clear(ids[:3])["why"] == {"ended": 3}
    with pytest.raises(ProjectError, match="again"):  # never used, so it was forgotten
        other.register("m", nobody["clearance"]["id"], True)
    example = other.clear_file(Upload("e.csv", other.example()))
    assert example["why"]["unknown"] == 5 and example["notCovered"] == ["home_address"]


def test_your_own_training_code_can_use_it(own, tmp_path):
    run, text = own
    server, url = serving(run)
    try:
        rows = [line.split(",") for line in text.splitlines()[1:]]
        plain, allowed = (ConsentCheck(url, run.systems.add(n, trains=t)["key"]) for n, t in (("a", False), ("b", True)))
        with pytest.raises(ConsentProblem, match="cannot do that"):
            plain.clear([rows[0][0]], "clinic-a")
        with pytest.raises(ConsentProblem, match="name"):
            allowed.clear([rows[0][0]], "clinic-a", ["name", "age"])
        keep, clearance = allowed.clear([r[0] for r in rows], "clinic-a", ["age", "sugar", "diabetes"])
        x, y = np.array([[float(r[2]), float(r[5])] for r in rows])[keep], np.array([float(r[6]) for r in rows])[keep]
        weights = np.linalg.lstsq(np.c_[x, np.ones(len(x))], y, rcond=None)[0]
        (tmp_path / "model.bin").write_bytes(weights.tobytes())
        assert allowed.register("line", clearance, tmp_path / "model.bin")["people"] == len(keep)
        assert allowed.current("line")["current"]
        run.withdraw([run.numbers("clinic-a")[rows[keep[0]][0].lower()][0]])
        with pytest.raises(ConsentProblem, match="1 people in line have withdrawn"):
            allowed.current("line")
        with pytest.raises(ConsentProblem, match="no such model"):
            allowed.current("other")
        with pytest.raises(ConsentProblem, match="sameTerms"):
            allowed._call("/api/clear", {"people": ["1"]})
    finally:
        server.shutdown()
        server.server_close()
    with pytest.raises(ConsentProblem, match="did not answer"):
        allowed.current("line")


def test_links_for_everyone(own):
    run, _ = own
    mine = run.personal_link(run.manager.history(run.providers[0].consent_ids()[0])[0]["consentId"])
    links = run.everyones_links("clinic-a")
    assert len(links) == len(run.providers[0].consent_ids()) - 1 and all(n.startswith("a-") for n, _, _ in links)
    number, consent_id, secret = links[5]
    assert run.desk.owner_of(secret) == consent_id == run.numbers("clinic-a")[number][0]
    assert run.desk.owner_of(mine) and run.everyones_links("clinic-a") == []
    run.withdraw([consent_id])
    new = run.everyones_links("clinic-a", again=True)
    assert len(new) == len(links) and not run.desk.owner_of(mine) and consent_id not in {c for _, c, _ in new}
    with pytest.raises(Exception, match="not a provider"):
        run.everyones_links("nowhere")


def test_the_attack_learns_nothing_from_our_model_but_would_from_one_that_remembers(make_run):
    run = make_run(people=1500)
    out = run.attack()
    assert abs(out["score"] - 0.5) < out["chance"] < 0.2
    provider = run.providers[0]
    data = provider._load()
    honest = provider.attack(run.coordinator.store.get("served", "models"), *run.fresh_list())["0"][0]
    # A model that remembers: its own people always get the label they were trained with.
    data["y"] = np.where(data["shard"] == 0, provider_guess(run, data), 1 - provider_guess(run, data)).astype(float)
    assert provider.attack(run.coordinator.store.get("served", "models"), *run.fresh_list())["0"][0] > 0.9 > honest
    assert make_run("one", overrides={"training": {"shards": 1, "rounds": 3}}).attack() == {"score": None, "chance": None}


def provider_guess(run, data):
    from consenttrace.provider import score
    p = score(run.coordinator.contract["model"], [run.coordinator.store.get("served", "models")["0"]], data["x"])
    return (p > 0.5).astype(int)


def test_the_score_counts_ties_as_half():
    assert auc(np.array([1.0, 1.0, 1.0, 1.0]), np.array([0, 1, 0, 1])) == 0.5
    assert auc(np.array([0.1, 0.4, 0.4, 0.9]), np.array([0, 0, 1, 1])) == 0.875
    assert auc(np.array([0.1, 0.2]), np.array([1, 1])) is None
