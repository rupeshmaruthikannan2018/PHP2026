"""Own files, connected systems, more languages and the preview."""

import hashlib
import hmac
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from conftest import someone_trained
from consenttrace import bundle, cli, compliance, languages, project, standard, verify
from consenttrace.demo_data import SCENARIOS
from consenttrace.scenario import NotPossible
from consenttrace.server import Dashboard
from consenttrace.systems import SystemsError, send


@pytest.fixture
def folder(tmp_path):
    out = project.template(tmp_path / "mine", 260)
    yield out
    SCENARIOS.pop("my-project", None)


def change(folder, **new):
    path = folder / "project.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), **new}), encoding="utf-8")


def edit(folder, line, **new):
    path = folder / "clinic-a.csv"
    lines = path.read_text(encoding="utf-8").splitlines()
    cells = dict(zip(lines[0].split(","), lines[line - 1].split(",")))
    cells.update(new)
    lines[line - 1] = ",".join(cells.values())
    path.write_text("\n".join(lines), encoding="utf-8-sig")  # as Excel saves it


def test_own_files_train_and_check_out(folder, tmp_path):
    edit(folder, 2, consent="no")
    edit(folder, 3, adult="no")
    edit(folder, 4, age="17")
    edit(folder, 5, consent="yes", max_steps="1", synthetic="no", adult="yes", age="40", consent_date="31-10-2026")
    edit(folder, 6, consent="yes", consent_date="2024-01-01", consent_expires="2025-01-01", adult="yes", age="40")
    name = project.load(folder)
    run = cli.build(tmp_path / "data", name)
    try:
        report = verify.check(bundle.audit_bundle(run), bundle.trust_file(run))
        assert report.ok, report.as_dict()
        refused = run.provider("clinic-a").summary(run.manager.latest()[1])["intake"]["refused"]
        assert refused["child"] >= 2 and refused["expired"] == 1 and refused["no consent"] >= 1
        ids = dict((row.split(",")[1], row.split(",")[3]) for row in (
            run.folder / "consent-ids" / "clinic-a.csv").read_text().splitlines()[1:])
        assert "2" not in ids
        consent = run.manager.history(ids["5"])[0]
        assert consent["source"] == "imported" and consent["permission"]["maxUses"] == 1
        assert consent["permission"]["uses"] == ["federated"]
        dash = Dashboard({name: run})
        assert dash.state(name)["origin"]["own"]
        with pytest.raises(NotPossible, match="real consents"):
            dash.withdraw_random(name)
        who = dash.person(name, ids["5"])
        assert who["check"]["ok"] and "exact text people agreed to" in who["receipt"]["notice"]["text"]
        assert standard.consent_record(who["receipt"], run.clock())
        assert "s.5(2)" in compliance.markdown(run)
        assert run.renew(ids["5"], "en")  # the full notice is shown for this one
        run.check_project()
        run.spec = {**run.spec, "purpose": "Something else"}
        with pytest.raises(NotPossible, match="new name"):
            run.check_project()
    finally:
        run.close()


@pytest.mark.parametrize("cells,problem", [
    ({"age": "old"}, "line 9: age is old, not a number"),
    ({"bmi": "-3"}, "line 9: bmi"),
    ({"sex": "x"}, "line 9: sex is x"),
    ({"diabetes": "2"}, "line 9: diabetes must be 0 or 1"),
    ({"consent": "maybe"}, "line 9: consent must be yes or no"),
    ({"consent": "yes", "consent_date": ""}, "line 9: a consent needs its date"),
    ({"consent": "yes", "consent_date": "2999-01-01"}, "in the future"),
    ({"consent": "yes", "consent_date": "soon"}, "line 9: soon is not a date"),
    ({"consent": "yes", "language": "te"}, "no text for language te"),
    ({"consent": "yes", "max_steps": "0"}, "max_steps"),
])
def test_a_bad_cell_is_named(folder, cells, problem):
    edit(folder, 9, **cells)
    with pytest.raises(project.ProjectError) as error:
        project.rows(SCENARIOS[project.load(folder)], time.time())
    assert problem in str(error.value)


@pytest.mark.parametrize("new,problem", [
    ({"name": "../x"}, "name must"),
    ({"name": "health"}, "name must"),
    ({"providers": {"one": "one.csv"}}, "two providers"),
    ({"providers": {"consent-manager": "a.csv", "b2": "b.csv"}}, "cannot be used"),
    ({"purposeText": {"hi": "x"}}, "English"),
    ({"label": {"name": "consent", "meaning": "x"}}, "another meaning"),
    ({"features": [{"name": "a", "min": 5, "max": 1}]}, "min and max"),
    ({"features": [{"name": "a", "min": 0, "max": 1, "fromNote": "("}]}, "valid pattern"),
    ({"groups": ["nothing"]}, "groups"),
    ({"contact": ""}, "contact"),
    ({"features": [{"name": "a: b", "min": 0, "max": 1}]}, "colon"),
])
def test_a_bad_project_is_refused(folder, new, problem):
    change(folder, **new)
    with pytest.raises(project.ProjectError, match=problem):
        project.load(folder)


def test_nothing_is_stored_when_a_file_is_wrong(folder, tmp_path, capsys):
    edit(folder, 9, age="old")
    argv = ["export", "--project", str(folder), "--data", str(tmp_path / "d"), "--one-process",
            "--out", str(tmp_path / "e")]
    assert cli.main(argv) == 2
    assert "clinic-a.csv line 9" in capsys.readouterr().err
    edit(folder, 9, age="50")
    assert cli.main(argv) == 0 and (tmp_path / "e" / "audit.json.gz").exists()


def test_systems_hear_of_each_change(make_run):
    run = make_run()
    system = run.systems.add("Hospital records")
    assert run.systems.owner(system["key"]) == system["id"] and run.systems.owner("sys-x") is None
    _, _, first = someone_trained(run)
    assert run.consent_status(first)["live"] and run.consent_status("x")["why"] == "unknown"
    second = run.renew(first, "en")
    assert run.consent_status(first)["consentId"] == second
    run.withdraw([first])
    run.withdraw([first])  # a second time says nothing new
    heard = run.systems.waiting(system["id"])
    assert [(e["kind"], e["consentId"]) for e in heard if e["kind"] == "changed"] == [("changed", first), ("changed", second)]
    assert sorted(e["consentId"] for e in heard if e["kind"] == "withdrawn") == sorted([first, second])
    assert run.consent_status(first)["why"] == "withdrawn"
    other = run.systems.add("Other")
    assert run.systems.confirm(other["id"], [heard[0]["id"]]) == 0  # not its message
    assert run.systems.confirm(system["id"], [e["id"] for e in heard]) == len(heard)
    assert run.systems.waiting(system["id"]) == []
    run.systems.remove(system["id"])
    assert run.systems.owner(system["key"]) is None


def test_systems_hear_when_a_consent_runs_out(make_run):
    run = make_run()
    run.housekeep()
    system = run.systems.add("Hospital records")
    soon = run.ending()
    run.test_clock.now += 30 * 86400
    run.housekeep()
    run.housekeep()
    heard = [e["consentId"] for e in run.systems.waiting(system["id"])]
    assert soon and sorted(heard) == sorted(soon)


@pytest.mark.parametrize("url", ["http://example.com/x", "ftp://x", "https://", "https://a:b@example.com", "https://[x"])
def test_unsafe_addresses_are_refused(make_run, url):
    with pytest.raises(SystemsError):
        make_run(train=False).systems.add("x", url)


def test_messages_are_signed_and_sent_until_taken(make_run):
    run, seen, answers = make_run(), [], [500, 302, 200]

    class Hook(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((body, self.headers["X-Signature"]))
            self.send_response(answers[len(seen) - 1])
            self.send_header("Location", "http://127.0.0.1:1/")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        system = run.systems.add("Hospital", f"http://127.0.0.1:{server.server_port}/hook")
        dash = Dashboard({"health": run})
        _, _, who = someone_trained(run)
        run.withdraw([who])
        dash.deliver()
        dash.deliver()
        assert run.systems.listing()[0]["waiting"] == 1
        dash.deliver()
        dash.deliver()
        assert run.systems.listing()[0]["waiting"] == 0 and len(seen) == 3
        body, signature = seen[-1]
        assert signature == hmac.new(system["key"].encode(), body, hashlib.sha256).hexdigest()
        assert json.loads(body)["events"][0]["consentId"] == who
    finally:
        server.shutdown()
        server.server_close()
    assert not send({"url": f"http://127.0.0.1:{server.server_port}/", "key": "k"}, [], 1)


def test_preview_says_what_a_withdrawal_does(make_run):
    run = make_run()
    _, _, who = someone_trained(run)
    told = run.preview(bundle.personal_receipt(run, who))
    run.withdraw([who])
    plan = run.coordinator.plan()
    assert told["steps"] == plan["steps"] > 0 and told["dropped"] == bool(plan["drops"])
    assert told["synthetic"] == (run.coordinator.live_synthetic() is None)


def test_a_language_file_is_checked_then_used(tmp_path, make_run):
    pack = languages.blank("te")
    pack["notice"] = {**pack["notice"], "name": "తెలుగు", "title": "TE title"}
    kept = {n: {k: dict(s[k]) for k in languages.PER_SCENARIO} for n, s in SCENARIOS.items()}
    try:
        (tmp_path / "te.json").write_text(json.dumps(pack), encoding="utf-8")
        languages.load_all(tmp_path)
        run = make_run(train=False)
        assert "te" in run.languages and run.notice(run.providers[0].name, "te")["title"] == "TE title"
    finally:
        languages.TEXT.pop("te", None)
        languages.WORDS.pop("te", None)
        for name, texts in kept.items():
            SCENARIOS[name].update(texts)
    for spoil, problem in [
            (lambda p: p["words"].pop("Withdraw consent"), "missing"),
            (lambda p: p["notice"].update(who="no slots"), "must keep"),
            (lambda p: p["notice"]["form"].update(yes=" "), "is empty"),
            (lambda p: p.update(code="en"), "code")]:
        bad = json.loads(json.dumps(pack))
        spoil(bad)
        with pytest.raises(languages.LanguageError, match=problem):
            languages.add(bad)
    assert "te" not in languages.TEXT


def test_commands_write_the_examples(tmp_path, capsys):
    assert cli.main(["template", "--out", str(tmp_path / "p")]) == 0
    assert cli.main(["template", "--out", str(tmp_path / "p")]) == 2 and "not empty" in capsys.readouterr().err
    assert cli.main(["language", "te", "--out", str(tmp_path / "te.json")]) == 0
    assert json.loads((tmp_path / "te.json").read_text(encoding="utf-8"))["code"] == "te"
    assert cli.main(["language", "te", "--out", str(tmp_path / "te.json")]) == 2  # never overwritten


def test_useless_and_unlikely_data_is_pointed_out(folder):
    name = project.load(folder)
    edit(folder, 9, consent="yes", age="999")
    rows = project.rows(SCENARIOS[name], time.time())
    assert project.outside(SCENARIOS[name], rows) == 1
    head = (folder / "clinic-a.csv").read_text(encoding="utf-8-sig").splitlines()[0].split(",").index("diabetes")
    for file in ("clinic-a.csv", "clinic-b.csv"):
        lines = [r.split(",") for r in (folder / file).read_text(encoding="utf-8-sig").splitlines()]
        for r in lines[1:]:
            r[head] = "0"
        (folder / file).write_text("\n".join(map(",".join, lines)), encoding="utf-8")
    with pytest.raises(project.ProjectError, match="same for everyone"):
        project.rows(SCENARIOS[name], time.time())
