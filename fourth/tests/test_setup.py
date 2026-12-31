"""Setting up a project in the browser, from chosen files to a trained model."""

import json
import threading
import time
import urllib.error
import urllib.request

import pytest
from consenttrace import bundle, cli, project, verify
from consenttrace.demo_data import EXAMPLES, SCENARIOS
from consenttrace.project import ProjectError, Upload
from consenttrace.server import make_server
from consenttrace.setup import Setup, example

TEXTS = {"title": "My clinics", "purpose": "Find diabetes early.", "consumer": "City Lab", "contact": "a@example.com",
         "benefit": "Earlier checks.", "notices": {"en": "May we use your data?"}}


@pytest.fixture(autouse=True)
def forget():
    yield
    for name in set(SCENARIOS) - set(EXAMPLES):
        del SCENARIOS[name]


@pytest.fixture
def work(tmp_path):
    made = Setup({}, tmp_path / "w", lambda name, progress: cli.build(tmp_path / "w", name, progress=progress))
    yield made
    for run in made.runs.values():
        run.close()


def finished(work):
    end = time.time() + 90
    while not work.mine["done"]:
        assert time.time() < end
        time.sleep(0.05)
    return work.mine


def use(look):
    return {c["name"]: c["use"] for c in look["columns"]}


def test_from_files_to_a_checked_model_and_again_after_a_restart(work, tmp_path):
    work.files = example()
    look = work.look({})
    assert look["ask"] == {"role": "outcome", "choices": ["sex", "diabetes"]}
    wish = {**TEXTS, "use": {"diabetes": "outcome", "bmi": "leave"}, "columns": {"age": {"max": "110", "meaning": "Age in years"}}}
    look = work.look(wish)
    assert not look["error"] and look["people"] > 2700 and use(look)["bmi"] == "leave" and use(look)["name"] == "identity"
    assert next(c for c in look["columns"] if c["name"] == "name")["samples"] == ["Pe•••"]  # not shown in full
    work.create(wish)
    assert finished(work)["error"] == "" and work.files == []
    run = work.runs["my-clinics"]
    features = {f["name"]: f for f in run.coordinator.contract["features"]}
    assert set(features) == {"age", "sex", "sugar"} and (features["age"]["max"], features["age"]["meaning"]) == (110, "Age in years")
    assert verify.check(bundle.audit_bundle(run), bundle.trust_file(run)).ok
    found = run.known_as("a-00007") | run.known_as("A-00008") | run.known_as("A-00009")
    assert found and found <= {c for p in run.providers for c in p.consent_ids()} and not run.known_as("A-0000")
    # The names in the files are nowhere on disk. Windows lets nobody read the empty lock file.
    assert not any(b"Person 7" in f.read_bytes() for f in (tmp_path / "w").rglob("*") if f.is_file() and f.suffix != ".lock")
    run.close()
    del work.runs["my-clinics"], SCENARIOS["my-clinics"]
    assert cli.open_saved(tmp_path / "w") == ["my-clinics"]
    work.runs["my-clinics"] = again = cli.build(tmp_path / "w", "my-clinics")
    late = example()[0].text.replace("A-0", "L-0").splitlines()[:6]
    assert sum(again.add_people("clinic-a", Upload("late.csv", "\n".join(late)))) == 5


def test_mistakes_are_listed_and_can_be_left_out(work):
    a, b = example()
    lines = a.text.splitlines()
    for i in (3, 9):
        lines[i] = lines[i].replace(lines[i].split(",")[2], "old", 1)
    work.files = [Upload("a.csv", "\n".join(lines).replace(",", ";")), b]  # semicolons are fine too
    wish = {**TEXTS, "use": {"diabetes": "outcome", "age": "learn"}}
    look = work.look(wish)
    assert "age has" in look["error"]  # told to learn from it, but it is full of words now
    look = work.look({**wish, "use": {"diabetes": "outcome"}, "columns": {}})
    assert not look["error"] and use(look)["age"] == "leave"
    lines = b.text.splitlines()
    lines[4] = lines[4].replace("yes,2", "yes,x2", 1)
    lines[5] = lines[5].replace("yes,2", "yes,x2", 1)
    work.files = [a, Upload("b.csv", "\n".join(lines))]
    wish = {**TEXTS, "use": {"diabetes": "outcome"}}
    look = work.look(wish)
    assert look["problemCount"] >= 1 and "b.csv line" in look["problems"][0]
    with pytest.raises(ProjectError, match="is not a date"):
        work.create(wish)
    work.create({**wish, "skip": True})
    assert finished(work)["error"] == ""


def test_it_says_what_is_missing(work):
    with pytest.raises(ProjectError, match="choose one or more"):
        work.choose([])
    with pytest.raises(ProjectError, match="not a CSV"):
        work.choose([{"name": "book.csv", "text": "PK\x03\x04"}])
    assert "who agreed" in work.choose([{"name": "a.csv", "text": "x,y\n1,2\n"}, {"name": "b.csv", "text": "x,y\n1,2\n"}])["error"]
    a, b = example()
    work.files = [a, b]
    for key, why in (("title", "a name"), ("consumer", "who builds"), ("benefit", "possible")):
        with pytest.raises(ProjectError, match=why):
            work.create({**TEXTS, key: " ", "use": {"diabetes": "outcome"}})
    with pytest.raises(ProjectError, match="people agreed to"):
        work.create({**TEXTS, "notices": {}, "use": {"diabetes": "outcome"}})
    with pytest.raises(ProjectError, match="min and max"):
        work.create({**TEXTS, "use": {"diabetes": "outcome"}, "columns": {"age": {"min": "90", "max": "20"}}})
    assert not work.runs and work.mine is None


def test_a_build_that_fails_leaves_nothing_behind(work, tmp_path):
    def fail(name, progress):
        raise RuntimeError("no room on the disk")
    work.build, work.files = fail, example()
    work.create({**TEXTS, "use": {"diabetes": "outcome"}})
    assert finished(work)["error"] == "no room on the disk"
    assert not (tmp_path / "w" / "my-clinics").exists() and "my-clinics" not in SCENARIOS and work.files


def test_a_set_up_that_was_cut_short_is_cleared_away(tmp_path):
    folder = project.template(tmp_path / "w" / "half")
    assert cli.open_saved(tmp_path / "w") == [] and not folder.exists() and "my-project" not in SCENARIOS


def test_organisation_names_in_any_script(work):
    a, _ = example()
    rows = a.text.splitlines()
    names = ["दिल्ली", "சென்னை", "B"]
    text = "\n".join([rows[0] + ",clinic", *(f"{r},{names[i % 3]}" for i, r in enumerate(rows[1:]))])
    work.files = [Upload("all.csv", text)]
    look = work.look({"use": {"diabetes": "outcome", "clinic": "organisation"}})
    assert not look["error"] and use(look)["clinic"] == "organisation"
    assert len(look["spec"]["providers"]) == 3 and "organisation-b" in look["spec"]["providers"]


def test_only_the_operator_can_set_up_and_an_empty_program_says_so(work):
    server, url = make_server(work.runs, 0, "secret", setup=work)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def call(path, body=None, token="secret"):
        request = urllib.request.Request(url.split("/#")[0] + path, None if body is None else json.dumps(body).encode(), {"X-Token": token})
        try:
            with urllib.request.urlopen(request) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    try:
        assert call("/api/state") == (200, {"empty": True})
        assert call("/api/setup")[1]["projects"] == 0
        assert call("/api/setup", token="x")[0] == call("/api/setup/example", {}, "")[0] == 401
        assert call("/api/setup/look", {})[0] == 409 and call("/api/setup/look")[0] == 404
        assert call("/api/setup/nothing", {})[0] == 404 and call("/api/duties")[0] == 404
        assert call("/api/setup/example", {})[1]["ask"]["choices"] == ["sex", "diabetes"]
        assert call("/api/setup/look", {"use": 5})[0] == 400
        big = {"files": [{"name": "a.csv", "text": "x\n" * 100_000}]}
        assert call("/api/setup/files", big)[0] == 200 and call("/api/setup/look", big)[0] == 413
    finally:
        server.shutdown()
        server.server_close()


def test_files_dropped_on_the_start_file_open_in_the_browser(tmp_path, monkeypatch):
    started = {}
    monkeypatch.setattr("consenttrace.server.serve", lambda runs, port, show, setup, **where: started.update(runs=runs, show=show, setup=setup) or 0)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "old excel.csv").write_bytes("name,consent\nJosé,yes\n".encode("cp1252"))
    assert cli.main([str(tmp_path / "old excel.csv")]) == 0
    assert started["show"] and started["runs"] == {} and started["setup"].files == [Upload("old excel.csv", "name,consent\nJosé,yes\n")]


def test_the_guess_in_the_terminal_names_what_is_kept_out(tmp_path, capsys):
    folder = project.template(tmp_path / "p")
    assert cli.main(["new", str(folder / "clinic-a.csv"), str(folder / "clinic-b.csv"), "--label", "diabetes", "--out", str(tmp_path / "g")]) == 0
    said = capsys.readouterr().out
    assert "not learned from: person_id, name, consent" in said and "serve --project" in said
