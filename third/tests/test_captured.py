"""Runs captured from outside, what people and a judge say about them, cost, reports and the assistant connection."""
import json
import threading
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from faultline import Harness, Store, demo, diagnose, judge, record, replay
from faultline.assistant import MODERN, Assistant, serve
from faultline.check import Reworded
from faultline.cli import main
from faultline.listen import Recorder, make_handler
from faultline.reports import amount, comparison_markdown, junit, tests_markdown as as_markdown
from faultline.server import App
from faultline.setup import price

from .toy import Walker, harness

CALL = {"id": "c1", "type": "function", "function": {"name": "look", "arguments": '{"id": 1}'}}
ASK = [{"role": "user", "content": "what is it?"}]


def served(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class Service(BaseHTTPRequestHandler):
    """A model service that looks once and then answers, whole or in pieces."""
    seen: list = []

    def log_message(self, *_):
        pass

    def do_GET(self):
        self._reply(b'{"data": []}', "application/json")

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Service.seen.append(self.headers.get("Authorization"))
        if body.get("model") == "busy":
            self.send_response(429)
            self.send_header("Retry-After", "7")
            self.end_headers()
            return self.wfile.write(b'{"error": "slow down"}')
        done = any(m["role"] == "tool" for m in body["messages"])
        if not body.get("stream"):
            message = {"role": "assistant", "content": "a lamp"} if done else {"role": "assistant", "content": None, "tool_calls": [CALL]}
            return self._reply(json.dumps({"choices": [{"message": message}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}).encode(), "application/json")
        half = {**CALL, "index": 0, "function": {"name": "look", "arguments": '{"id"'}}
        parts = [{"content": "a "}, {"content": "lamp"}] if done else [{"tool_calls": [half]}, {"tool_calls": [{"index": 0, "function": {"arguments": ": 1}"}}]}]
        lines = [json.dumps({"choices": [{"delta": d}]}) for d in parts] + [json.dumps({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}), "[DONE]"]
        self._reply("".join(f"data: {x}\n\n" for x in lines).encode(), "text/event-stream")

    def _reply(self, data, kind):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def between(tmp_path):
    """An address that records, in front of the service."""
    store = Store(tmp_path / "l.db")
    real, address = served(Service)
    ours, listening = served(make_handler(Recorder(store, "mine"), address + "/v1"))

    def post(body, path="/v1/chat/completions", headers=None):
        request = urllib.request.Request(listening + path, json.dumps(body).encode(), {
            "Content-Type": "application/json", "Authorization": "Bearer secret-key", **(headers or {})})
        with urllib.request.urlopen(request) as reply:
            return reply.read().decode()

    yield store, post
    for server in (ours, real):
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("stream", [False, True])
def test_an_agent_is_recorded_by_changing_its_address(between, tmp_path, stream):
    store, post = between
    post({"messages": ASK, "model": "m", "stream": stream})
    again = [*ASK, {"role": "assistant", "content": "" if stream else None, "tool_calls": [CALL]}, {"role": "tool", "tool_call_id": "c1", "content": "lamp"}]
    assert "lamp" in post({"messages": again, "model": "m", "stream": stream})
    row, = store.list()
    run = store.get(row["id"])
    assert (run.status, run.agent, run.model, run.output) == ("unjudged", "mine", "m", "a lamp")
    assert [len(run.steps), run.steps[0].results[0].result, run.steps[0].response["tool_calls"][0]["function"]["arguments"]] == [2, "lamp", '{"id": 1}']
    assert [s.tokens_in for s in run.steps] == [10, 10]
    assert Service.seen[-1] == "Bearer secret-key"  # it reached the service
    assert b"secret-key" not in b"".join(p.read_bytes() for p in tmp_path.iterdir())  # and nothing else


def test_equal_conversations_stay_apart_and_a_missed_beginning_is_rebuilt(tmp_path):
    store = Store(tmp_path / "r.db")
    recorder = Recorder(store)
    said, answer = {"content": None, "tool_calls": [CALL]}, {"role": "tool", "tool_call_id": "c1", "content": "x"}
    first, second = recorder.add(ASK, said), recorder.add(ASK, said)
    follow = [*ASK, {"role": "assistant", **said}, answer]
    recorder.add(follow, {"content": "one"})
    recorder.add(follow, {"content": "two"})
    assert first.id != second.id and [len(store.get(r.id).steps) for r in (first, second)] == [2, 2]
    late = recorder.add(follow, {"content": "three"})  # neither is waiting any more
    assert late.id not in (first.id, second.id) and len(late.steps) == 2 and late.steps[0].results[0].result == "x"


def test_refusals_of_the_service_and_other_paths_pass_through(between):
    store, post = between
    with pytest.raises(urllib.error.HTTPError) as stop:
        post({"messages": ASK, "model": "busy"})
    assert stop.value.code == 429 and stop.value.headers["Retry-After"] == "7"
    with pytest.raises(urllib.error.HTTPError) as stop:
        post({"messages": ASK}, headers={"Origin": "https://evil.example"})
    assert stop.value.code == 403 and store.list() == []


def test_traces_that_arrive_in_parts_become_one_run(between):
    store, post = between

    def span(at, given, said):
        text = lambda k, v: {"key": k, "value": {"stringValue": json.dumps(v)}}
        return {"resourceSpans": [{"scopeSpans": [{"spans": [{"traceId": "abc", "startTimeUnixNano": str(at), "attributes": [
            text("gen_ai.input.messages", [{"role": "user", "parts": [{"type": "text", "content": given}]}]),
            text("gen_ai.output.messages", [{"role": "assistant", "parts": [{"type": "text", "content": said}]}])]}]}]}]}

    post(span(1, "hi", "one"), "/v1/traces")
    store.mark("abc", "failed", "rude")
    post(span(2, "more", "two"), "/v1/traces")
    assert len(store.get("abc").steps) == 2 and store.get("abc").status == "failed"  # the mark survives
    with pytest.raises(urllib.error.HTTPError) as stop:
        post({}, "/v1/traces", {"Content-Type": "application/x-protobuf"})
    assert "http/json" in stop.value.read().decode()


def captured(store, *texts):
    return [Recorder(store).add(ASK, {"content": t}).id for t in texts]


def test_a_person_wins_over_the_judge_and_nothing_wins_over_the_agents_check(tmp_path):
    store = Store(tmp_path / "k.db")
    run_id, = captured(store, "a lamp")
    store.judgement(run_id, "passed", "fine")
    assert store.get(run_id).status == "passed"
    store.mark(run_id, "failed", "wrong lamp", ["lamp", "lamp", " "])
    assert (store.get(run_id).status, store.get(run_id).reason) == ("failed", "wrong lamp")
    assert store.list(search="LAMP wrong")[0]["tags"] == ["lamp"]
    store.mark(run_id)
    assert store.get(run_id).status == "passed" and store.said(run_id)["mark"] is None
    own = record(harness, {"length": 2}, Walker())
    store.add(own)
    store.mark(own.id, "failed")
    assert store.get(own.id).status == "passed" and store.overview()["check_wrong"] == 1


def test_a_captured_run_is_never_claimed_to_be_proven(tmp_path):
    store = Store(tmp_path / "n.db")
    run_id, = captured(store, "a lamp")
    with pytest.raises(ValueError, match="nobody has said"):
        diagnose(harness, store.get(run_id), Walker())
    store.mark(run_id, "failed")
    assert diagnose(harness, store.get(run_id), Walker()).verdict == "not_replayable"


def honest(messages, seed=0, **_):
    return {"content": "PASS: it is a lamp" if "a lamp" in messages[0]["content"].split("----")[1] else "Hmm.\nFAIL: no lamp"}


def generous(messages, **_):
    return {"content": "PASS: great"}


def test_a_judge_is_measured_before_it_is_believed(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    store = Store("faultline.db")
    ids = captured(store, *["a lamp", "a cat"] * 6)
    for i, run_id in enumerate(ids[:10]):
        store.mark(run_id, "passed" if i % 2 == 0 else "failed")
    command = ["judge", "--rubric", "It says what it is.", "--model"]
    assert main([*command, "tests.test_captured:generous"]) == 1
    assert "nothing was judged" in capsys.readouterr().out and store.get(ids[10]).status == "unjudged"
    assert main([*command, "tests.test_captured:honest"]) == 0
    assert "right 10 times" in capsys.readouterr().out
    assert [store.get(i).status for i in ids[10:]] == ["passed", "failed"] and store.get(ids[11]).reason == "no lamp"


def test_a_judge_that_gives_no_answer_decides_nothing():
    run = record(harness, {"length": 2}, Walker())
    assert judge.judge_run(run, lambda m, **k: {"content": "maybe"}, "x")[0] is None
    votes = iter(["PASS: a", "FAIL: b", "FAIL: c"])
    assert judge.judge_run(run, lambda m, **k: {"content": next(votes)}, "x") == (False, "b")


def test_agreement_does_not_reward_always_saying_yes():
    yes = judge.agreement([(True, True)] * 9 + [(False, True)])
    assert yes["same"] == 9 and yes["kappa"] == 0 and yes["missed"] == 1
    assert judge.agreement([(True, True), (False, False)])["kappa"] == 1


def test_a_judge_can_be_the_check_of_an_agent_and_replays_agree():
    asked = []

    def model(messages, seed=0, **_):
        asked.append(seed)
        return {"content": "PASS: ok" if "'wrong'" not in messages[0]["content"] else "FAIL: wrong turn"}

    judged = Harness(harness.world, harness.agent, harness.call_tool, judge.JudgeCheck(model, "No wrong turns.", look=lambda w: str(w.moves)))
    run = record(judged, {"length": 4}, Walker(at={2: 1.0}))
    assert (run.status, run.reason) == ("failed", "wrong turn")
    before = len(asked)
    assert replay(judged, run, Walker(), 4).status == "failed" and len(asked) == before  # same work, same verdict
    assert diagnose(judged, run, Walker()).step == 2


class Metered(Walker):
    name = "metered"

    def __call__(self, messages, **options):
        return {**super().__call__(messages, **options), "_tokens": 100, "_tokens_in": 1000}


metered, careless = Metered(), Metered(slip=0.2)
careless.name = "careless"


def task(number):
    return {"length": 4, "request": f"walk {number}"}


def test_cost_and_reliability_reach_the_overview(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    base = ["--harness", "tests.toy:harness", "--tasks", "tests.test_captured:task", "--price", "\u20b91,\u20b910"]
    assert main(["record", *base, "--model", "tests.test_captured:careless", "--count", "6", "--repeat", "4"]) == 0
    assert "Of 6 tasks tried 4 times" in capsys.readouterr().out
    agent, = Store("faultline.db").overview()["agents"]
    assert agent["cost"] == pytest.approx(4 * (1000 * 1 + 100 * 10) / 1e6) and agent["currency"] == "\u20b9"
    assert agent["repeated"] == 6 and agent["tokens"] == 4400 and agent["cost_per_pass"] > agent["cost"]
    unknown = record(harness, {"length": 4}, careless)
    unknown.status = "unjudged"  # its cost says nothing about what a pass costs
    Store("faultline.db").add(unknown)
    assert Store("faultline.db").overview()["agents"][0]["cost_per_pass"] == pytest.approx(agent["cost_per_pass"])
    assert main(["overview"]) == 0
    assert "per solved task" in capsys.readouterr().out
    out = tmp_path / "s.md"
    assert main(["compare", *base, "--model", "tests.test_captured:careless", "--to-model", "tests.test_captured:metered", "--to-price", "2,2",
                 "--count", "30", "--summary", str(out), "--need", "0.9"]) == 0
    assert "| Cost per run | \u20b90.008000 | $0.008800 |" in out.read_text(encoding="utf-8")
    assert main(["compare", *base, "--model", "tests.test_captured:metered", "--to-model", "tests.test_captured:careless", "--count", "9", "--need", "1"]) == 1


@pytest.mark.parametrize("text,value", [("0.15,0.60", (0.15, 0.6, "$")), ("\u20ac3, \u20ac15", (3, 15, "\u20ac")), ("INR 5,10", (5, 10, "INR"))])
def test_prices_are_read(text, value):
    assert price(text) == value


def test_a_strange_price_is_explained():
    with pytest.raises(SystemExit, match="two numbers"):
        price("cheap")
    assert (amount(0), amount(0.0004), amount(12.345)) == ("$0.0000", "$0.000400", "$12.35")


def test_another_prompt_can_be_tried_without_touching_the_agent():
    seen = []
    model = Reworded(lambda m, **k: seen.append(m) or {"content": "ok"}, "be kind")
    model([{"role": "system", "content": "old"}, *ASK], seed=1)
    model(ASK)
    assert [m[0]["content"] for m in seen] == ["be kind", "be kind"] and [len(m) for m in seen] == [2, 2]


def test_reports_survive_any_text():
    results = [{"name": 'a"<b>\x00', "good": False, "detail": "1 | 2 <script>\n\x1b"}, {"name": "c", "good": True, "detail": ""}]
    suite = ET.fromstring(junit(results).encode())
    assert suite.get("failures") == "1" and suite[0][0].text.startswith("1 | 2 <script>")
    assert "1 \\| 2 &lt;script>" in as_markdown(results)


def test_a_failing_test_reaches_the_build_system(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = Store("faultline.db")
    assert main(["demo", "--no-page", "--db", "faultline.db"]) == 0
    assert "newly pass" in comparison_markdown(store.comparisons()[0])
    main(["export", "--tests", "cases"])
    flags = ["--harness", "faultline.demo:harness", "--samples", "2"]
    code = main(["test", "cases", *flags, "--model", "faultline.demo:model", "--junit", "j.xml", "--summary", "s.md"])
    suite = ET.parse("j.xml").getroot()
    assert code == (int(suite.get("failures")) > 0) and "stay fixed" in (tmp_path / "s.md").read_text(encoding="utf-8")


@pytest.fixture
def assistant(tmp_path):
    store = Store(tmp_path / "a.db")
    store.add(*[record(demo.harness, demo.make_task(n), demo.model, seed=n) for n in range(30)])
    return Assistant(App(store, demo.harness, demo.model))


def use(assistant, name, **args):
    result = assistant.answer({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}})["result"]
    text = result["content"][0]["text"]
    return result["isError"], text if result["isError"] else json.loads(text)


def test_an_assistant_can_find_a_cause(assistant):
    runs = use(assistant, "list_runs", status="failed", limit=3)[1]
    failed, found = use(assistant, "find_cause", run_id=runs[0]["id"])
    assert len(runs) == 3 and not failed and found["verdict"] in ("confirmed", "beyond_agent", "no_single_step")
    assert use(assistant, "show_run", run_id=runs[0]["id"])[1]["steps"][0]["step"] == 1
    assert use(assistant, "show_run", run_id="x") == (True, "ValueError: no run x")
    assert use(assistant, "try_decision", run_id=runs[0]["id"], step=0, text="x") == (True, "ValueError: there is no such step")
    assert use(assistant, "delete_everything")[0]


def test_without_an_agent_it_only_looks(tmp_path):
    only = Assistant(App(Store(tmp_path / "o.db")))
    tools = only.answer({"id": 1, "method": "tools/list"})["result"]["tools"]
    assert len(tools) == 4 and all(t["annotations"]["readOnlyHint"] for t in tools)


def test_both_styles_of_the_protocol_are_answered(assistant):
    old = assistant.answer({"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})["result"]
    assert old["protocolVersion"] == "2025-06-18" and assistant.answer({"method": "notifications/initialized"}) is None
    meta = lambda v: {"_meta": {"io.modelcontextprotocol/protocolVersion": v}}
    new = assistant.answer({"id": 2, "method": "tools/list", "params": meta(MODERN)})["result"]
    assert new["resultType"] == "complete" and new["cacheScope"] == "private"
    assert assistant.answer({"id": 3, "method": "tools/list", "params": meta("1999-01-01")})["error"]["code"] == -32022
    assert assistant.answer({"id": 4, "method": "resources/list"})["error"]["code"] == -32601


def test_what_an_agent_prints_stays_out_of_the_messages(tmp_path, capsys):
    store = Store(tmp_path / "p.db")
    loud = Harness(demo.Desk, lambda ctx, task: print("chatter") or demo.agent(ctx, task), demo.Desk.call, demo.check, max_steps=12)
    run = next(r for r in (record(loud, demo.make_task(n), demo.model, seed=n) for n in range(30)) if not r.passed)
    store.add(run)
    capsys.readouterr()
    serve(store, loud, demo.model, lines=[json.dumps({"id": 1, "method": "tools/call", "params": {"name": "find_cause", "arguments": {"run_id": run.id}}}), "nonsense", ""])
    lines = capsys.readouterr().out.splitlines()
    assert [("result" in json.loads(x)) for x in lines] == [True, False]
