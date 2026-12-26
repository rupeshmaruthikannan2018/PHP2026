"""What a newcomer meets first: the demo, the settings file, hints, search, and work done for many runs at once."""
import json
import threading

import pytest

from faultline import Store, check_setup, demo, record
from faultline.cli import main
from faultline.server import App, static_page

from .toy import Walker, harness

slips = Walker(at={2: 1.0})


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_the_demo_shows_every_step_without_a_model(folder, capsys):
    assert main(["demo", "--no-page", "--db", "d.db"]) == 0
    out = capsys.readouterr().out
    store = Store("d.db")
    assert "days ago" in out and store.lessons() and store.comparisons()[0]["verdict"] == "The new version is better."
    kept = [r["rule"]["text"] for r in store.rules() if r["accepted"]]
    assert kept == ["Use refund only when \u201cdays ago\u201d is between 1 and 30."]
    assert store.summary()["verdicts"]["beyond_agent"]  # it also shows a failure that cannot be proven


def test_without_a_command_it_says_where_to_start(folder, capsys):
    assert main([]) == 0
    assert "faultline demo" in capsys.readouterr().out


def test_a_mistyped_command_is_recognised(folder, capsys):
    with pytest.raises(SystemExit):
        main(["dignose"])
    assert "Did you mean `faultline diagnose`" in capsys.readouterr().err


def test_settings_are_typed_once(folder, capsys):
    (folder / "faultline.json").write_text(json.dumps({
        "harness": "tests.toy:harness", "model": "tests.test_easy_start:slips", "tasks": "tests.test_easy_start:task", "count": 3}))
    assert main(["record"]) == 0
    assert "0 of 3 runs passed" in capsys.readouterr().out
    assert main(["record", "--model", "tests.test_app:good", "--count", "2"]) == 0  # a flag wins over the file
    assert "2 of 2 runs passed" in capsys.readouterr().out
    assert main(["diagnose", "--save", "--model", "tests.test_app:good"]) == 0
    out = capsys.readouterr().out
    assert "3 of 3 causes proven" in out and "Next:" in out
    assert main(["compare", "--to-model", "tests.test_app:good", "--count", "8"]) == 0
    assert Store("faultline.db").comparisons()[0]["change"] == "model tests.test_app:good"


def task(number):
    return {"length": 4, "request": f"walk number {number}"}


@pytest.mark.parametrize("text,says", [("{", "not valid JSON"), ("[]", "names and values"), ('{"modle": "x"}', "Did you mean 'model'")])
def test_a_broken_settings_file_is_explained(folder, text, says):
    (folder / "faultline.json").write_text(text)
    with pytest.raises(SystemExit, match=says):
        main(["patterns"])


def test_a_missing_setting_says_where_to_keep_it(folder, capsys):
    with pytest.raises(SystemExit):
        main(["record"])
    assert "faultline init" in capsys.readouterr().err


def test_init_writes_a_starter_that_can_be_replayed(folder, capsys):
    assert main(["init", "--yes"]) == 0
    space = {}
    exec((folder / "my_agent.py").read_text(encoding="utf-8"), space)

    def model(messages, tools=None, seed=None, **_):
        """Looks up both prices, then adds them up as asked."""
        words, prices = messages[1]["content"].split(), [int(m["content"]) for m in messages if m["role"] == "tool"]
        if len(prices) < 2:
            args = json.dumps({"item": words[4] if not prices else words[8]})
            return {"role": "assistant", "content": "", "tool_calls": [
                {"id": f"c{len(prices)}", "type": "function", "function": {"name": "get_price", "arguments": args}}]}
        return {"role": "assistant", "content": f"{int(words[2]) * prices[0] + int(words[6]) * prices[1]:,}"}

    result = check_setup(space["harness"], [space["make_task"](n) for n in range(5)], model)
    assert result.ready and all(r.passed for r in result.runs), [r.reason for r in result.runs]
    with pytest.raises(SystemExit, match="already here"):
        main(["init", "--yes"])


@pytest.mark.parametrize("pasted", ["nvapi-Ab12", "sk-proj-9x", "a1b2c3d4e5f6"])
def test_a_pasted_key_is_never_written(folder, pasted):
    with pytest.raises(SystemExit) as stop:
        main(["init", "--yes", "--key-env", pasted])
    assert pasted not in str(stop.value) and not list(folder.iterdir())
    main(["init", "--yes", "--key-env", "MY_API_KEY_2"])
    assert json.loads((folder / "faultline.json").read_text())["key_env"] == "MY_API_KEY_2"


def test_search_finds_what_the_list_shows(tmp_path):
    store = Store(tmp_path / "s.db")
    runs = [record(demo.harness, demo.make_task(n), demo.model, seed=n) for n in range(60)]
    store.add(*runs)
    item = next(i for i in demo.ITEMS if i.upper() != i)
    found = store.list(search=f"  {item.upper()} ", limit=100)
    assert {r["id"] for r in found} == {r.id for r in runs if item in r.task["request"] + r.reason} != set()
    assert store.list(search="100%") == [] and store.list(search=runs[3].id)[0]["id"] == runs[3].id
    assert all(r["status"] == "failed" for r in store.list(search=item, status="failed"))


def test_many_failures_are_looked_into_at_once_and_can_be_stopped(tmp_path):
    store = Store(tmp_path / "m.db")
    store.add(*[record(harness, task(n), slips) for n in range(5)])
    app = App(store, harness, Walker())
    assert app.diagnose_waiting({"stop": True}, 20) == {"looked": 0, "proven": 0}
    assert app.diagnose_waiting({}, 2) == {"looked": 2, "proven": 2}
    assert store.summary()["waiting"] == 3 and store.summary()["lessons"] == 2
    app.diagnose(store.list(verdict="none")[0]["id"])  # proven but not saved
    assert store.summary()["unsaved"] == 1 and app.save_all() == 1 and store.summary()["unsaved"] == 0


def test_a_running_job_reports_and_is_found_again(tmp_path):
    app, gate = App(Store(tmp_path / "j.db"), harness, Walker()), threading.Event()
    job = app.start(lambda job: gate.wait(5), "Waiting")
    assert app.active is job
    gate.set()
    while job["state"] in ("waiting", "running"):
        pass
    assert app.active is None and job["state"] == "done"


def test_the_report_carries_comparisons(folder):
    main(["demo", "--no-page", "--db", "d.db"])
    assert "the learned rules" in static_page(Store("d.db"), 10)
