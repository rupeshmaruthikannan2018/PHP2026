import json
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from faultline import OpenAIModel, Store, importers, judge, record
from faultline.cli import main, make_model, parser
from faultline.server import App, make_handler, static_page

from .toy import Walker, harness

ARGS = ["--harness", "tests.toy:harness", "--model", "tests.test_app:good"]
good = Walker()


@pytest.fixture
def broken(tmp_path):
    store = Store(tmp_path / "x.db")
    run = record(harness, {"length": 6}, Walker(at={3: 1.0}))
    store.add(run)
    return store, run


@pytest.fixture
def site(broken):
    store, run = broken
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(store, harness, good)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path, body=None, headers=None):
        request = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(),
                                         {"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(request) as reply:
                text = reply.read().decode()
                return reply.status, json.loads(text) if "json" in reply.headers["Content-Type"] and \
                    "ndjson" not in reply.headers["Content-Type"] else text
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    def wait(path, body):
        status, job = call(path, body)
        assert status == 202, job
        while job["state"] in ("waiting", "running"):
            time.sleep(0.02)
            job = call("/api/jobs/" + job["id"])[1]
        return job

    yield call, wait, run
    server.shutdown()
    server.server_close()


def test_the_whole_loop_through_the_page(site):
    call, wait, run = site
    assert "<title>Faultline</title>" in call("/")[1]
    assert call("/api/runs?status=failed")[1][0]["id"] == run.id
    assert wait(f"/api/runs/{run.id}/diagnose", {})["result"] == "confirmed"
    view = call(f"/api/runs/{run.id}")[1]
    assert view["diagnosis"]["step"] == 3 and view["steps"][3]["does"] == "move(way='wrong')"
    tried = wait(f"/api/runs/{run.id}/try", {"step": 3, "tool": "move", "arguments": {"way": "left"}})
    assert tried["result"]["confirmed"]
    assert call(f"/api/runs/{run.id}/save", {"proof": 0})[0] == 200
    assert wait("/api/lessons/test", {})["result"][0]["passes"] == 10
    assert json.loads(call("/api/export?format=dpo")[1])["chosen"]
    assert call("/api/rules")[1]["patterns"][0]["title"] == "Used move with the wrong way"
    assert wait("/api/rules/learn", {})["state"] == "done"
    call(f"/api/runs/{run.id}/forget", {"step": 3})
    assert call("/api/lessons")[1] == []


def test_bad_requests_are_explained(site):
    call, wait, run = site
    assert call("/api/runs/none")[0] == 404
    assert call(f"/api/runs/{run.id}/try", {"step": 1})[0] == 400
    assert call(f"/api/runs/{run.id}/save", {"proof": 0})[0] == 400
    assert call("/api/runs?limit=x")[0] == 400
    assert "already did" in wait(f"/api/runs/{run.id}/try", {"step": 3, "tool": "move", "arguments": {"way": "wrong"}})["error"]


def test_other_sites_are_refused(site):
    call, _, run = site
    assert call("/api/summary", headers={"Origin": "https://evil.example"})[0] == 403
    assert call("/api/summary", headers={"Host": "evil.example"})[0] == 403
    assert call(f"/api/runs/{run.id}/diagnose", {}, {"Content-Type": "text/plain"})[0] == 400


def test_static_page_cannot_be_broken_by_run_text(tmp_path):
    store = Store(tmp_path / "s.db")
    run = record(harness, {"length": 1, "title": "</script><script>alert(1)</script>"}, good)
    store.add(run)
    page = static_page(store)
    assert "</script><script>alert" not in page and "/*DATA*/null" not in page


def test_command_line_loop(tmp_path, capsys, monkeypatch):
    db = ["--db", str(tmp_path / "c.db")]
    tasks = tmp_path / "tasks.jsonl"
    tasks.write_text('{"length": 5}\n{"length": 4}\n', encoding="utf-8")
    assert main(["record", *db, "--harness", "tests.toy:harness", "--model", "tests.test_app:slips", "--tasks", str(tasks)]) == 0
    assert "0 of 2 runs passed" in capsys.readouterr().out
    assert main(["diagnose", *db, *ARGS, "--save"]) == 0
    assert "fixed: 6/6 succeed" in capsys.readouterr().out
    assert main(["patterns", *db]) == 0
    assert "2  Used move with the wrong way" in capsys.readouterr().out
    assert main(["rules", *db, *ARGS, "--out", str(tmp_path / "rules.json")]) == 0
    folder = str(tmp_path / "cases")
    main(["export", *db, "--tests", folder])
    assert main(["test", folder, *db, *ARGS]) == 0
    assert main(["test", folder, *db, "--harness", "tests.toy:harness", "--model", "tests.test_app:slips"]) == 1
    main(["export", *db, "--out", str(tmp_path / "o.jsonl")])
    assert len((tmp_path / "o.jsonl").read_text(encoding="utf-8").splitlines()) == 2
    run_id = Store(db[1]).list()[0]["id"]
    capsys.readouterr()
    assert main(["guess", run_id, *db, "--model", "tests.test_app:reader"]) == 0
    assert "step 3: bad turn" in capsys.readouterr().out
    assert main(["report", str(tmp_path / "r.html"), *db]) == 0


slips = Walker(at={2: 1.0})


def reader(messages, **_):
    return {"content": "STEP 3: bad turn"}


def test_import_conversation(broken):
    store, run = broken
    messages = run.steps[-1].messages + [run.steps[-1].response]
    imported = importers.load(json.dumps({"messages": messages, "reason": "bad"}))[0]
    assert len(imported.steps) == 6 and imported.steps[3].results[0].result == "moved wrong"
    assert importers.load(json.dumps(messages))[0].status == "unjudged"  # nothing says how it went
    with pytest.raises(ValueError):
        importers.load('{"x": 1}')


def test_import_opentelemetry():
    def attr(key, value):
        return {"key": key, "value": {"stringValue": value if isinstance(value, str) else json.dumps(value)}}

    user = {"role": "user", "parts": [{"type": "text", "content": "hi"}]}
    call = {"role": "assistant", "parts": [{"type": "tool_call", "id": "1", "name": "f", "arguments": {"a": 1}}]}
    answer = {"role": "tool", "parts": [{"type": "tool_call_response", "id": "1", "response": "ok"}]}
    done = {"role": "assistant", "parts": [{"type": "text", "content": "done"}]}
    spans = [
        {"traceId": "t1", "startTimeUnixNano": "2000000", "endTimeUnixNano": "5000000", "attributes": [
            attr("gen_ai.input.messages", [user, call, answer]), attr("gen_ai.output.messages", [done])],
         "status": {"code": 2, "message": "wrong answer"}},
        {"traceId": "t1", "startTimeUnixNano": "1000000", "endTimeUnixNano": "2000000", "attributes": [
            attr("gen_ai.request.model", "m"), attr("gen_ai.input.messages", [user]), attr("gen_ai.output.messages", [call])]},
    ]
    run = importers.load(json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}))[0]
    assert (run.status, run.reason, run.model, len(run.steps)) == ("failed", "wrong answer", "m", 2)
    assert run.steps[0].results[0].result == "ok" and run.steps[1].response["content"] == "done"


def test_judge_reads_the_step_number(broken):
    _, run = broken
    assert judge.guess(run, lambda m, **k: {"content": "STEP 4: wrong turn"}) == (3, "wrong turn")
    assert judge.guess(run, lambda m, **k: {"content": "STEP 40: x"})[0] is None
    assert judge.guess(run, lambda m, **k: {"content": "no idea"})[0] is None


@pytest.fixture
def service():
    """A model service that limits the rate twice, says how long to wait, and then answers."""
    asked = []

    class Limited(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            asked.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            busy = len(asked) <= 2
            body = b"{}" if busy else json.dumps({"choices": [{"message": {"content": "ok"}}]}).encode()
            self.send_response(429 if busy else 200)
            if busy:
                self.send_header("Retry-After", "0.1")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Limited)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/v1", asked
    server.shutdown()


def test_a_rate_limit_is_waited_out_as_the_service_asks(service):
    url, asked = service
    started = time.monotonic()
    assert OpenAIModel(url, "m")([{"role": "user", "content": "hi"}])["content"] == "ok"
    assert len(asked) == 3 and time.monotonic() - started < 0.9


def test_extra_fields_reach_the_service(service):
    url, asked = service
    args = parser().parse_args(["record", "--harness", "x:y", "--tasks", "x:y", "--model", "m", "--url", url, "--max-tokens", "9",
                                "--param", "reasoning_effort=low", "--param", 'chat={"thinking":false}'])
    make_model(args)([{"role": "user", "content": "hi"}])
    assert (asked[-1]["reasoning_effort"], asked[-1]["chat"], asked[-1]["max_tokens"]) == ("low", {"thinking": False}, 9)


def test_other_languages_and_broken_text_reach_the_page(tmp_path):
    store = Store(tmp_path / "x.db")
    run = record(harness, {"length": 1, "title": "\u0b85\u0bae\u0bcd\u0bae\u0bbe \ud83d"}, Walker())
    store.add(run)
    out = tmp_path / "page.html"
    assert main(["report", str(out), "--db", str(tmp_path / "x.db")]) == 0
    assert "\u0b85\u0bae\u0bcd\u0bae\u0bbe" in out.read_text(encoding="utf-8")


def test_a_wrong_file_is_explained_without_a_traceback(tmp_path, capsys):
    broken = tmp_path / "not.db"
    broken.write_text("this is not a database, just some text that is long enough", encoding="utf-8")
    assert main(["patterns", "--db", str(broken)]) == 2
    assert main(["import", str(tmp_path / "missing.json"), "--db", str(tmp_path / "y.db")]) == 2
    assert capsys.readouterr().err.count("Stopped:") == 2
