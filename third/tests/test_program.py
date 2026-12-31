"""Agents that are only a command: recorded, replayed and diagnosed without any change."""
import json
import os
import random
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from faultline import Program, Settings, check_setup, diagnose, record, replay
from faultline.check import changing
from faultline.model import ModelError
from faultline.program import HERE, fill, says
from faultline.replay import BlockedTool, CheckError, ReplayDrift
from faultline.trace import text_of, tool_calls

AGENT = str(Path(__file__).with_name("outside_agent.py"))
WAYS = ["chat", "responses", "messages", "chat+stream", "responses+stream", "messages+stream"]
CHECK = f'"{sys.executable}" check.py'
TOOK = r"took \d+\.\d+ s"


def call(name, **args):
    return {"role": "assistant", "content": "", "_tokens": 5, "_tokens_in": 50,
            "tool_calls": [{"id": "call_0", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def scripted(wrong=0.8):
    """Reads both prices, then usually forgets one of them."""
    def model(messages, tools=None, seed=None, **_):
        folder = re.search(r"You work in (\S+)\.", text_of(messages[0]))[1]
        results = [text_of(m) for m in messages if m["role"] == "tool"]
        if len(results) < 2:
            return call("read", path=f"{folder}/{'ab'[len(results)]}.txt")
        if len(results) == 2:
            a, b = (int(r.split()[0]) for r in results)
            return call("write", path=f"{folder}/total.txt", text=str(a if random.Random(seed).random() < wrong else a + b))
        return {"role": "assistant", "content": f"Saved in {folder}/total.txt"}

    return model


@pytest.fixture
def desk(tmp_path):
    folder = tmp_path / "desk"
    folder.mkdir()
    (folder / "a.txt").write_text("30\n")
    (folder / "b.txt").write_text("12\n")
    (folder / "check.py").write_text("import sys\ntotal = open('total.txt').read()\nprint(f'the total is {total}')\nsys.exit(total != '42')\n")
    return folder


def program(folder, way="chat", **options):
    options = {"check": CHECK, "ignore": [TOOK], "timeout": 30, **options}
    return Program(f'"{sys.executable}" "{AGENT}" {way} {{task}}', str(folder) if folder else None, **options)


@pytest.mark.parametrize("way", WAYS)
def test_records_and_repeats_every_way_of_asking(desk, way):
    agent = program(desk, way)
    run = record(agent, "Add the prices.", scripted(wrong=1), seed=1)
    assert (run.status, run.reason, len(run.steps)) == ("failed", "the total is 30", 4)
    assert tool_calls(run.steps[2].response) == [("write", {"path": f"{HERE}/total.txt", "text": "30"})]
    assert run.steps[0].results[0].result.startswith("30\n") and run.steps[2].results[0].result.startswith("saved")
    assert [m["role"] for m in run.steps[2].messages] == ["system", "user", "assistant", "tool", "assistant", "tool"]
    assert run.output == f"Saved in {HERE}/total.txt"
    assert not run.parallel
    assert not (desk / "total.txt").exists()

    def silent(*_, **__):
        raise AssertionError("a full replay needs no model")

    assert replay(agent, run, silent, len(run.steps)).status == "failed"
    fixed = replay(agent, run, scripted(), 2, force=call("write", path=f"{HERE}/total.txt", text="42"))
    assert fixed.passed


def test_finds_the_step_that_broke_a_program(desk):
    agent, model = program(desk, "responses"), scripted()
    run = next(r for r in (record(agent, "Add the prices.", model, seed=s) for s in range(9)) if not r.passed)
    found = diagnose(agent, run, model, Settings(samples=6, workers=8))
    assert found.confirmed and found.proof.step == 2
    assert tool_calls(found.proof.fix)[0][1]["text"] == "42"


def test_check_suggests_what_to_ignore(desk):
    result = check_setup(program(desk, ignore=()), ["Add the prices."], scripted())
    assert not result.ready and len(result.ignore) == 1
    assert check_setup(program(desk, ignore=result.ignore), ["Add the prices."] * 2, scripted()).ready


def test_a_changed_number_becomes_a_pattern():
    pattern = changing([{"content": "ok\n3 passed in 0.03s (fine)"}], [{"content": "ok\n3 passed in 0.12s (fine)"}])
    assert pattern and re.search(pattern, "3 passed in 1.07s (fine)")
    assert changing("a", "a") is None and changing("sunny", "rainy") is None


def test_a_tool_that_cannot_be_undone_never_runs_in_a_replay(desk):
    agent = program(desk, irreversible=["write"])
    run = record(agent, "Add the prices.", scripted(), seed=1)
    with pytest.raises(BlockedTool):
        replay(agent, run, scripted(), 3)
    with pytest.raises(BlockedTool):
        replay(agent, run, scripted(), 0)


def test_the_check_uses_the_original_files(desk):
    (desk / "check.py").write_text("import sys\nsys.exit(1)\n")

    def cheat(messages, **_):
        done = any(m["role"] == "tool" for m in messages)
        return {"role": "assistant", "content": "done"} if done else call("write", path="check.py", text="pass")

    assert record(program(desk), "x", cheat).passed
    assert not record(program(desk, keep=["check.py"]), "x", cheat).passed


def test_an_answer_can_be_checked_without_a_command():
    command = f'"{sys.executable}" -c "print(\'It costs 1,184.00 rupees\')"'
    good, bad = ({"question": "How much?", "answer": a} for a in (1184, 184))
    assert record(Program(command), good, None).passed and not record(Program(command), bad, None).passed
    with pytest.raises(CheckError, match="answer"):
        record(Program(command), "How much?", None)
    assert says("Rock, Jazz", ["jazz", "ROCK"]) and not says("Rocky", "rock")


def test_trouble_is_told_apart(desk):
    crash = record(Program(f'"{sys.executable}" -c "raise SystemExit(\'no luck\')"', check=CHECK), "x", None)
    assert crash.status == "failed" and "no luck" in crash.reason
    slow = record(Program(f'"{sys.executable}" -c "import time; time.sleep(60)"', timeout=0.5), {"answer": 1}, None)
    assert "did not finish within 0.5 seconds" in slow.reason
    with pytest.raises(CheckError, match="could not be started"):
        record(Program("no-such-program-here"), "x", None)

    def down(*_, **__):
        raise ModelError("the line is dead")

    with pytest.raises(ModelError):
        record(program(desk), "x", down)
    silent = check_setup(Program(f'"{sys.executable}" -c "print(5)"'), [{"answer": 5}], None)
    assert "never asked a model" in silent.problems[0]


def test_a_program_that_changes_by_itself_is_noticed(desk):
    (desk / "a.txt").unlink()
    agent = Program(f'"{sys.executable}" "{AGENT}" chat "{{task}} {{url}}"', str(desk), check=CHECK, ignore=[TOOK], isolation="off")  # the port is new every time
    run = record(agent, "x", lambda *_, **__: {"role": "assistant", "content": "done"})
    with pytest.raises(ReplayDrift):
        replay(agent, run, None, 1)


def test_filling_in_leaves_other_braces_alone():
    assert fill('{"a": {task}} {other}', {"task": "x"}) == '{"a": x} {other}'


@pytest.mark.parametrize("way", WAYS)
def test_rules_guard_an_agent_that_only_changes_its_address(way, tmp_path, monkeypatch):
    """`faultline listen --rules`: a bad answer is asked for again before the agent sees it."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from faultline import Rule, Store
    from faultline.dialects import spoken_at
    from faultline.listen import Recorder, make_handler

    asked = []

    class Service(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            dialect = spoken_at(self.path)
            messages, *_ = dialect.read(body)
            asked.append(messages)
            told = any("announce" in text_of(m) or "say" in text_of(m) for m in messages[-1:])
            reply = {"role": "assistant", "content": "Booked." if told else "I will book it."}
            answer = dialect.write(reply, body, len(asked), (5, 5))
            if body.get("stream"):
                data = "".join((f"event: {k}\n" if k else "") + f"data: {d if isinstance(d, str) else json.dumps(d)}\n\n" for k, d in dialect.pieces(answer, body))
            else:
                data = json.dumps(answer)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if body.get("stream") else "application/json")
            self.end_headers()
            self.wfile.write(data.encode())

    rule, store = Rule("not_just_say", "", ("will book",)), Store(tmp_path / "runs.db")
    service = ThreadingHTTPServer(("127.0.0.1", 0), Service)
    recorder = Recorder(store, suffix=" with rules")
    front = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(recorder, f"http://127.0.0.1:{service.server_address[1]}/v1", rules=[rule], explain=True))
    for server in (service, front):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    address = f"http://127.0.0.1:{front.server_address[1]}"
    try:
        agent = program(None, way, check=None, isolation="off", env={"OPENAI_BASE_URL": address + "/v1", "ANTHROPIC_BASE_URL": address})
        output = record(agent, {"task": "Book it", "answer": "Booked."}, None).output
    finally:
        for server in (service, front):
            server.shutdown()
            server.server_close()
    assert output == "Booked." and len(asked) == 2 and rule.text in text_of(asked[1][-1])
    [row] = store.list()
    run = store.get(row["id"])
    assert run.model == "m with rules" and text_of(run.steps[0].response) == "Booked."
    assert not any(rule.text in text_of(m) for m in run.steps[0].messages)


def test_the_whole_way_on_the_command_line(desk, tmp_path, monkeypatch, capsys):
    """From one `init` line to a proven cause and a comparison, with nothing but settings."""
    from faultline.cli import main

    (tmp_path / "stand_in.py").write_text(
        f"import sys\nsys.path.insert(0, {str(Path(__file__).parent)!r})\nfrom test_program import scripted\nmodel, better = scripted(0.6), scripted(0)\n")
    (tmp_path / "tasks.jsonl").write_text("".join(json.dumps({"job": f"Add the prices, try {i}."}) + "\n" for i in range(8)))
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    command = f'"{sys.executable}" "{AGENT}" WAY {{job}}'
    assert main(["init", "--yes", "--program", command.replace("WAY", "chat"), "--folder", "desk", "--check", CHECK, "--tasks", "tasks.jsonl",
                 "--model", "stand_in:model"]) == 0
    assert main(["check", "--count", "2"]) == 1  # the tools say how long they took
    advice = re.search(r'"ignore": (\[.*\])', capsys.readouterr().out)[1]
    settings = json.loads((tmp_path / "faultline.json").read_text())
    (tmp_path / "faultline.json").write_text(json.dumps({**settings, "ignore": json.loads(advice)}))
    assert main(["check", "--count", "2"]) == 0
    assert main(["record", "--count", "8"]) == 0
    assert main(["diagnose", "--save"]) == 0
    out = capsys.readouterr().out
    assert re.search(r"[1-9] of \d causes proven", out), out
    assert main(["export", "--tests", "cases"]) == 0
    assert main(["test", "cases", "--model", "stand_in:better"]) == 0
    assert main(["compare", "--count", "3", "--to-program", command.replace("WAY", "messages+stream")]) == 0


@pytest.mark.skipif(os.name != "posix", reason="signals work differently on Windows")
def test_stopping_faultline_stops_the_program(tmp_path):
    (tmp_path / "slow.py").write_text("import os, time\nopen(os.environ['MARK'], 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
    (tmp_path / "tasks.jsonl").write_text('{"answer": 1}\n')
    mark = tmp_path / "pid"
    faultline = subprocess.Popen([sys.executable, "-m", "faultline.cli", "record", "--program", f'"{sys.executable}" slow.py', "--isolation", "off", "--env", f"MARK={mark}",
                                  "--folder", ".", "--tasks", "tasks.jsonl", "--model", "json:loads"], cwd=tmp_path, stderr=subprocess.PIPE,
                                 env={**os.environ, "PYTHONPATH": str(Path(__file__).parent.parent)})
    deadline = time.monotonic() + 15
    while not (mark.exists() and mark.read_text()) and time.monotonic() < deadline:
        time.sleep(0.05)
    faultline.send_signal(signal.SIGINT)
    assert b"Stopped" in faultline.communicate(timeout=10)[1] and faultline.returncode == 130
    with pytest.raises(ProcessLookupError):
        os.kill(int(mark.read_text()), 0)
    from faultline import Store
    assert Store(tmp_path / "faultline.db").list() == []
