"""A passport that travels with a model, the way to other tools, and the privacy ledger."""

import base64
import copy
import json
import threading

import pytest
from conftest import someone_trained
from consenttrace import bundle, cli, ledger, lineage, project, verify
from consenttrace.client import ConsentCheck
from consenttrace.coordinator import Offline, TrainingError
from consenttrace.crypto import digest
from consenttrace.mlflow_link import AT, STATE, TAKEN, RegistryLink
from consenttrace.scenario import DAY, NotPossible
from consenttrace.server import make_server


def problems(report):
    return [p for c in report.checks for p in c["problems"]]


def test_a_passport_holds_for_its_file_and_its_time_only(make_run, tmp_path, capsys):
    run = make_run()
    made, file, trust, now = run.passport(), run.model_file(), bundle.trust_file(run), run.test_clock.now
    assert verify.check(made, trust, now=now, file=file).ok
    assert "no longer" not in json.dumps(made) and not any(c in json.dumps(made) for c in run.providers[0].consent_ids()[:50])
    assert "ended 3 days ago" in problems(verify.check(made, trust, now=now + 10.5 * DAY, file=file))[0]
    assert "signed in the future" in problems(verify.check(made, trust, now=now - DAY, file=file))[0]
    assert "another model file" in problems(verify.check(made, trust, now=now, file=file + b" "))[0]
    for change in ({"until": now + 900 * DAY}, {"epsilon": 0.1}, {"approved": True}):
        bad = copy.deepcopy(made)
        bad["statement"].update(change)
        assert not verify.check(bad, trust, now=now, file=file).ok
    # The model builder alone cannot make one, and cannot move one to other weights.
    forged = copy.deepcopy(made)
    forged["statement"] = run.coordinator.signer.sign(forged["statement"])
    assert not verify.check(forged, trust, now=now, file=file).ok
    model = json.loads(file)
    model["weights"]["0"][0] += 1
    other = json.dumps(model).encode()
    moved = {**made, "builder": run.coordinator.signer.sign({**made["builder"], "file": verify.sha(other)})}
    assert "other weights" in problems(verify.check(moved, trust, now=now, file=other))[0]
    bundle.write(tmp_path / "p.json", made)
    verify.main([str(tmp_path / "p.json")])
    assert "no --model file" in capsys.readouterr().out


def test_no_passport_while_something_is_wrong(make_run):
    run = make_run()
    co = run.coordinator
    release, entries = run._release_steps()
    parts = (run.manager.withdrawal_record(), *run.fresh_list(), None, 7)
    ask = run.auditor.certify_release
    assert ask(co.contract, release, entries, *parts)["stepsRedone"] == 12
    with pytest.raises(ValueError, match="do not lead|step is missing"):
        ask(co.contract, release, entries[1:], *parts)
    _, _, who = someone_trained(run)
    old = run.manager.withdrawal_record()
    run.note_withdrawal([who])  # the builder has not reacted, and asks for a passport all the same
    with pytest.raises(ValueError, match="someone who left"):
        ask(co.contract, release, entries, run.manager.withdrawal_record(), *run.manager.latest(), None, 7)
    with pytest.raises(ValueError, match="signature"):
        ask(co.contract, release, entries, {**old, "at": old["at"] + 1}, *run.manager.latest(), None, 7)
    run.test_clock.now += 1000
    with pytest.raises(ValueError, match="too old"):
        ask(co.contract, release, entries, old, *run.fresh_list(), None, 7)
    with pytest.raises(NotPossible, match="rebuilt first"):
        run.passport()
    run.rebuild()
    assert verify.check(run.passport(), bundle.trust_file(run), now=run.test_clock.now, file=run.model_file()).ok
    for days in (0, 31, True):
        with pytest.raises(NotPossible):
            run.passport(days)
    people_in = run.providers[0].people_in
    run.providers[0].people_in = lambda keys: (_ for _ in ()).throw(Offline("away"))
    with pytest.raises(Offline):
        run.passport()
    run.providers[0].people_in = people_in


def test_an_unapproved_release_gets_no_passport(make_run):
    run = make_run(overrides={"release": {"approval": True}})
    with pytest.raises(TrainingError, match="approve"):
        run.passport()
    release, entries = run._release_steps()
    with pytest.raises(ValueError, match="not approved"):
        run.auditor.certify_release(run.coordinator.contract, release, entries, run.manager.withdrawal_record(), *run.fresh_list(), None, 7)
    run.coordinator.approve(release["index"], "rules", "someone")
    assert run.passport()["statement"]["approved"]


@pytest.fixture
def outside(make_run, tmp_path):
    """A model trained elsewhere, watched through the client of a connected system."""
    run = make_run()
    server, url = make_server({"health": run}, 0, "secret")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    check = ConsentCheck(url.split("/#")[0], run.connect_system("trainer", trains=True)["key"])
    ids = [c for c in run.providers[0].consent_ids(True) if run.manager.history(c)[-1]["permission"]["maxUses"] is None][:60]
    file = tmp_path / "risk.bin"
    file.write_bytes(b"weights")

    def register():
        return check.register("risk", check.clear(ids)[1], file)

    yield run, check, ids, file, register
    server.shutdown()
    server.server_close()


def test_a_passport_for_a_model_from_another_tool(outside):
    run, check, ids, file, register = outside
    register()
    made = check.passport("risk")
    report = verify.check(made, bundle.trust_file(run), now=run.test_clock.now, file=file.read_bytes())
    assert report.ok and "Nobody here saw" in str(report.checks) and made["statement"]["peopleAtLeast"] == 50
    assert not verify.check(made, bundle.trust_file(run), now=run.test_clock.now, file=b"x").ok
    run.withdraw([ids[0]])
    with pytest.raises(Exception, match="trained again first"):
        check.passport("risk")


class Registry:
    """The few MLflow client calls the link uses. `experiments/mlflow_check.py` runs it on the real MLflow."""

    def __init__(self):
        self.tags, self.aliases = {}, {}

    def set_model_version_tag(self, name, version, key, value):
        self.tags.setdefault((name, str(version)), {})[key] = value

    def _shown(self, name, version):
        return type("Version", (), {"name": name, "version": version, "tags": self.tags.get((name, version), {})})

    def search_model_versions(self):
        return [self._shown(*key) for key in self.tags]

    def get_model_version(self, name, version):
        return self._shown(name, str(version))

    def get_registered_model(self, name):
        return type("Model", (), {"aliases": dict(self.aliases)})

    def delete_registered_model_alias(self, name, alias):
        del self.aliases[alias]


def test_a_registry_stops_pointing_to_a_model_after_a_withdrawal(outside):
    run, check, ids, _, register = outside
    registry = Registry()
    link = RegistryLink(check, registry)
    link.attach("risk", 1, register())
    registry.set_model_version_tag("other", "1", "team", "x")
    registry.aliases = {"champion": "1", "old": "7"}
    assert link.sync() == {"risk/1": "current"} and registry.aliases["champion"] == "1"
    run.withdraw([ids[0]])
    assert link.sync() == {"risk/1": "stop"} and registry.aliases == {"old": "7"}
    tags = registry.tags["risk", "1"]
    assert tags[STATE] == "stop" and tags[TAKEN] == "champion" and tags[AT]
    ids.remove(ids[0])
    link.attach("risk", 2, register())
    registry.aliases["champion"] = "2"
    assert link.sync() == {"risk/1": "stop", "risk/2": "current"} and registry.aliases["champion"] == "2"
    check._key = "wrong"  # no answer worth trusting: say so, and leave the choice to the caller
    assert set(link.sync().values()) == {"unknown"} and registry.aliases["champion"] == "2"


def test_lineage_for_a_catalogue_names_nobody(make_run):
    run = make_run()
    _, _, who = someone_trained(run)
    run.withdraw([who])
    run.rebuild()
    text = lineage.encode(run).decode()
    found = [json.loads(line) for line in text.splitlines()]
    assert sum(e["job"]["name"] == "train-part-1" for e in found) == 2
    newest = [e for e in found if e["job"]["name"] == "train-part-1"][-1]
    batches = newest["inputs"][0]["facets"]["consentTrace_batches"]["batches"]
    assert len(batches) == 6 and {b["step"].split("/")[2] for b in batches} >= {"1"}
    evidence = bundle.audit_bundle(run)
    for table in evidence["leaves"].values():
        for leaf in list(table.values())[:200]:
            assert leaf["unit"] not in text and leaf["consentId"] not in text
    assert len({e["run"]["runId"] for e in found}) == len(found)
    assert lineage.encode(run).decode() == text  # sent twice, a catalogue sees the same runs


def test_the_privacy_ledger_adds_up(make_run):
    run = make_run()
    _, _, who = someone_trained(run)
    run.withdraw([who])
    run.rebuild()
    book = ledger.ledger(run)
    assert max(p["epsilon"] for p in book["parts"]) == book["epsilon"] == pytest.approx(run.coordinator.epsilon())
    assert book["parts"][0]["rebuilds"] == 1 and book["parts"][0]["steps"] > 6 == book["parts"][0]["inModel"]
    assert book["parts"][1]["steps"] == 6 and book["syntheticSets"] == 2 and len(book["releases"]) == 2


def test_people_in_two_projects_are_found_and_added_up(tmp_path):
    folder, runs = project.template(tmp_path / "p", people=120), {}
    text = json.loads((folder / "project.json").read_text(encoding="utf-8"))
    for name in ("first", "second"):
        (folder / "project.json").write_text(json.dumps({**text, "name": name, "title": name, "settings": {
            "privacyLimit": 8, "steps": 4}}), encoding="utf-8")
        runs[name] = cli.build(tmp_path / "w", project.load(folder))
    try:
        assert ledger.across({"first": runs["first"]}) == []
        both = ledger.across(runs)
        assert both[0]["projects"] == ["first", "second"] and both[0]["people"] > 100
        assert both[0]["epsilon"] == pytest.approx(2 * runs["first"].coordinator.epsilon())
    finally:
        for run in runs.values():
            run.close()


def test_the_evidence_is_the_only_place_with_lists(make_run):
    """What leaves the program for others holds no list of people and no withdrawal list."""
    run = make_run()
    shown = json.dumps(run.passport())
    assert base64.b64encode(run.manager.latest()[1]).decode() not in shown
    assert digest(run.coordinator.last_release()) in shown
