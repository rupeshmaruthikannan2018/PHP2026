"""Runs that go to other tools or other people, and results that other programs read."""
import json
import time

import pytest

from faultline import Run, Settings, Step, Store, ToolResult, diagnose, record
from faultline.assistant import Assistant
from faultline.cli import main
from faultline.importers import from_otel, load, to_otel
from faultline.listen import Sampled
from faultline.model import LimitReached, Meter
from faultline.redact import Redactor
from faultline.server import App
from tests.toy import Walker, harness, move


def sample(**more):
    ask = {"role": "user", "content": "Refund asha@example.com, order 4417"}
    first = {"role": "assistant", "content": "", "tool_calls": [{"id": "c0", "type": "function", "function": {"name": "refund", "arguments": '{"order": 4417, "why": "ப\\u0bb4ுது"}'}}]}
    tool = {"type": "function", "function": {"name": "refund", "parameters": {"type": "object"}}}
    steps = [Step([ask], first, [tool], [ToolResult("refund", {"order": 4417, "why": "பழுது"}, "Error: no", True)], 1200, 5, 60),
             Step([ask, first, {"role": "tool", "tool_call_id": "c0", "content": "Error: no"}], {"role": "assistant", "content": "Sorry."}, [tool], [], 800, 2, 90)]
    return Run(**{"task": {"question": ask["content"], "n": 3}, "steps": steps, "status": "failed", "reason": "not refunded", "output": "Sorry.", "agent": "desk",
                  "model": "m", "values": [[0, "now", 5]], "made": {"seed": 4}, **more})


def test_nothing_is_lost_on_the_way_through_opentelemetry():
    run = sample()
    [back] = load(json.dumps(to_otel([run])))
    assert back.source == "imported"  # so it is never replayed as if it had been recorded here
    assert {**back.to_dict(), "source": run.source} == run.to_dict()


def test_the_official_attributes_alone_are_enough_to_read_it():
    spans = to_otel([sample()])
    for span in spans["resourceSpans"][0]["scopeSpans"][0]["spans"]:
        span["attributes"] = [a for a in span["attributes"] if not a["key"].startswith("faultline.")]
    [back] = from_otel(spans)
    run = sample()
    assert [s.response for s in back.steps] == [{**s.response, **({"tool_calls": [{**c, "function": {"name": "refund", "arguments": json.dumps(json.loads(c["function"]["arguments"]))}}
                                                                                 for c in s.response["tool_calls"]]} if s.response.get("tool_calls") else {})} for s in run.steps]
    assert back.steps[0].results[0].result == "Error: no" and back.steps[0].tools == run.steps[0].tools
    assert (back.status, back.reason, back.agent, back.model, back.steps[0].tokens_in) == ("failed", "not refunded", "desk", "m", 60)


def open_inference(attributes):
    def value(v):
        return {"intValue": str(v)} if isinstance(v, int) else {"stringValue": v}
    return {"resourceSpans": [{"scopeSpans": [{"spans": [{"traceId": "ab" * 16, "spanId": "1" * 16, "name": "llm", "startTimeUnixNano": "1000000000", "endTimeUnixNano": "3000000000",
                                                         "attributes": [{"key": k, "value": value(v)} for k, v in attributes.items()]}]}]}]}


def test_reads_traces_from_phoenix():
    m = "llm.input_messages"
    [run] = load(json.dumps(open_inference({
        "openinference.span.kind": "LLM", "llm.model_name": "gpt-x", "llm.token_count.prompt": 11, "llm.token_count.completion": 3,
        f"{m}.0.message.role": "system", f"{m}.0.message.content": "Be brief.", f"{m}.1.message.role": "user",
        f"{m}.1.message.contents.0.message_content.type": "text", f"{m}.1.message.contents.0.message_content.text": "Weather?",
        "llm.output_messages.0.message.role": "assistant", "llm.output_messages.0.message.tool_calls.0.tool_call.id": "t1",
        "llm.output_messages.0.message.tool_calls.0.tool_call.function.name": "weather", "llm.output_messages.0.message.tool_calls.0.tool_call.function.arguments": '{"at": "Erode"}',
        "llm.tools.0.tool.json_schema": '{"type": "function", "function": {"name": "weather"}}'})))
    assert run.task == "Weather?" and run.model == "gpt-x" and [x["content"] for x in run.steps[0].messages] == ["Be brief.", "Weather?"]
    assert (run.steps[0].results[0].name, run.steps[0].results[0].args, run.steps[0].tokens_in, run.steps[0].ms) == ("weather", {"at": "Erode"}, 11, 2000)
    assert run.steps[0].tools[0]["function"]["name"] == "weather"


def test_traces_that_say_nothing_are_not_passed_over_in_silence(tmp_path, capsys):
    path = tmp_path / "t.json"
    path.write_text(json.dumps(open_inference({"http.method": "GET"})))
    assert main(["import", str(path), "--db", str(tmp_path / "x.db")]) == 1
    assert "1 of 1 traces hold no model call this can read" in capsys.readouterr().out


SECRETS = ["asha.k+x@example.co.in", "+91 98765 43210", "4111 1111 1111 1111", "sk-proj-Ab3dE6gH9jK2mN5pQ8rT", "nvapi-1a2B3c4D5e6F7g8H9i0J", "10.20.30.40",
           "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4", "hunter22", "AKIA2E4FGH6IJKL8MNOPqr1"]


def test_personal_data_and_keys_are_replaced():
    text = ("Write to asha.k+x@example.co.in or call +91 98765 43210. Card 4111 1111 1111 1111. Key sk-proj-Ab3dE6gH9jK2mN5pQ8rT and nvapi-1a2B3c4D5e6F7g8H9i0J "
            "from 10.20.30.40, eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4, password: hunter22, AKIA2E4FGH6IJKL8MNOPqr1")
    hide = Redactor()
    out = hide.text(text)
    assert not [s for s in SECRETS if s in out], out
    assert hide.text("again asha.k+x@example.co.in") == "again [email 1]"
    assert hide.value({"api_key": "abc", "n": 5, "token_count": 7, "list": ["a@b.org"]}) == {"api_key": hide.known["abc"], "n": 5, "token_count": 7, "list": ["[email 2]"]}


def test_ordinary_text_stays():
    plain = ("Order 4417 for 2,499.00 rupees on 2026-12-31 at 14:05, invoice 20261231000045, version 3.10.2, run af66bda22dd1, "
             "tokens used: see the table, get_customer_order_history, 1234 5678 9012 3456, src/faultline/diagnose.py")
    assert Redactor().text(plain) == plain
    assert Redactor([r"CUST-\d+"]).text("for CUST-991") == "for [hidden 1]"


def test_a_shared_file_has_no_private_data_unless_asked_for(tmp_path, capsys):
    db, out = str(tmp_path / "x.db"), tmp_path / "t.json"
    Store(db).add(sample())
    assert main(["export", "--traces", "--db", db, "--out", str(out)]) == 0
    assert "asha@" not in out.read_text() and "4417" in out.read_text()
    assert main(["export", "--traces", "--unredacted", "--db", db, "--out", str(out)]) == 0
    assert "asha@" in out.read_text()


def test_listening_can_keep_a_share_and_hide_private_data(tmp_path):
    store = Store(tmp_path / "x.db")
    part = Sampled(store, 0.3, Redactor())
    runs = [sample(id=f"{i:012x}") for i in range(400)]
    for run in runs:
        part.add(run)
        part.add(run)  # saved again as it grows
    kept = store.summary()["runs"]
    assert 90 < kept < 150
    row = store.get(store.list(limit=1)[0]["id"])
    assert "asha@" not in json.dumps(row.to_dict()) and row.made["share"] == 0.3
    assert "asha@" in json.dumps(runs[0].to_dict())  # the copy in use is untouched


def test_old_runs_can_be_removed(tmp_path):
    store, old = Store(tmp_path / "x.db"), time.time() - 40 * 86400
    store.add(*(sample(id=f"p{i}", status="passed", created=old) for i in range(5)), sample(id="f", created=old), sample(id="new", status="passed"))
    store.mark("p0", "passed")
    assert store.prune(30, dry_run=True) == 4 and store.summary()["runs"] == 7
    assert store.prune(30) == 4 and {r["id"] for r in store.list()} == {"p0", "f", "new"}
    assert store.get("f").to_dict() == sample(id="f", created=old).to_dict()
    assert store.prune(30, also_failed=True) == 1


# --- limits and what a result was made with

def test_a_limit_on_calls_is_never_passed():
    asked = []

    def model(messages, **k):
        asked.append(1)
        return Walker()(messages, **k)

    run = record(harness, {"length": 30}, Walker(at={11: 1.0}))
    found = diagnose(harness, run, model, Settings(max_calls=100))
    assert found.verdict == "out_of_budget" and "100 model calls" in found.detail and found.model_calls == len(asked) == 100
    assert diagnose(harness, run, model, Settings(max_calls=5000)).confirmed


def test_a_spent_limit_still_says_where_to_look():
    run = record(harness, {"length": 12}, Walker(at={5: 1.0}))
    found = diagnose(harness, run, Walker(), Settings(max_calls=250))
    assert found.verdict == "out_of_budget" and "Not proven, but worth a look: step 6." in found.detail


def test_a_limit_on_money():
    def model(messages, **k):
        return {**Walker()(messages, **k), "_tokens": 1000, "_tokens_in": 0}

    run = record(harness, {"length": 30}, Walker(at={11: 1.0}))
    found = diagnose(harness, run, model, Settings(max_cost=0.05, workers=1), price=(1, 1, "$"))
    assert found.verdict == "out_of_budget" and found.model_calls == 50 and found.tokens == 50_000
    with pytest.raises(ValueError, match="price"):
        Meter(max_cost=1)
    meter = Meter(max_calls=0)
    with pytest.raises(LimitReached):
        meter.wrap(model)([])


def test_a_result_says_what_it_was_made_with_and_what_changed(tmp_path):
    run = record(harness, {"length": 5}, Walker(at={2: 1.0}), seed=9)
    assert run.made["seed"] == 9 and run.made["model"] == "walker" and {"faultline", "python", "system", "code"} <= set(run.made)
    store = Store(tmp_path / "x.db")
    store.add(run)
    assert store.get(run.id).made == run.made
    same = diagnose(harness, run, Walker())
    assert same.notes == [] and same.made["settings"]["alpha"] == 0.05 and same.made["seed"] == 1
    other = Walker()
    other.name = "another"
    assert diagnose(harness, run, other).notes == ["The model changed since this run was recorded."]
    store.save_diagnosis(same)
    assert store.diagnosis(run.id).made == same.made


def test_an_outcome_that_is_mostly_stable_is_still_caught():
    from dataclasses import replace
    import random
    chance = random.Random(3)
    lucky = replace(harness, check=lambda *_: (chance.random() < 0.3, "bad luck"))
    run = next(r for r in (record(lucky, {"length": 3}, Walker()) for _ in range(20)) if not r.passed)
    found = diagnose(lucky, run, Walker())
    assert found.verdict == "unstable" and "exact repeats succeeded" in found.detail and found.model_calls == 0


# --- for other programs

def test_results_as_json(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "it.py").write_text("from tests.toy import Walker, harness\nbad, good = Walker(at={1: 1.0}), Walker()\nmake = lambda n: {'length': 4, 'n': n}\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    agent = ["--harness", "it:harness"]
    assert main(["record", *agent, "--model", "it:bad", "--tasks", "it:make", "--count", "2"]) == 0
    capsys.readouterr()
    assert main(["diagnose", *agent, "--model", "it:good", "--json"]) == 0
    out, err = capsys.readouterr()
    rows = json.loads(out)
    assert "causes proven" in err and [(r["verdict"], r["step"]) for r in rows] == [("confirmed", 2)] * 2
    assert rows[0]["tested"][0]["with_it"]["passed"] == 6 and rows[0]["model_calls"] > 0
    assert main(["compare", *agent, "--model", "it:bad", "--to-model", "it:good", "--tasks", "it:make", "--count", "8", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["after"]["passed"] == 8
    assert main(["check", *agent, "--model", "it:good", "--tasks", "it:make", "--count", "2", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ready"] is True


def test_an_assistant_can_only_look_until_replays_are_allowed(tmp_path):
    store = Store(tmp_path / "x.db")
    run = record(harness, {"length": 6}, Walker(at={2: 1.0}))
    store.add(run)

    def call(assistant, name, **args):
        reply = assistant.answer({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]
        return reply["isError"], reply["content"][0]["text"]

    looking = Assistant(App(store))
    listed = looking.answer({"id": 1, "method": "tools/list"})["result"]["tools"]
    assert all(t["annotations"]["readOnlyHint"] for t in listed) and "find_cause" not in {t["name"] for t in listed}
    capped = Assistant(App(store, harness, Walker()), max_calls=40)
    listed = capped.answer({"id": 1, "method": "tools/list"})["result"]["tools"]
    assert {t["name"] for t in listed if not t["annotations"]["readOnlyHint"]} == {"find_cause", "try_decision", "run_tests"}
    failed, text = call(capped, "find_cause", run_id=run.id)
    assert "out_of_budget" in text and capped.meter.calls == 40
