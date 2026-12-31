"""A replay repeats a program many times. None of that may reach anything real."""
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from faultline import Harness, Program, Settings, check_setup, diagnose, isolation, record, replay
from faultline.diagnose import NOT_REPLAYABLE
from faultline.replay import BlockedTool, CheckError

needs_linux = pytest.mark.skipif(bool(isolation.missing()), reason="this machine cannot keep programs apart")

# Tries everything a program could do to the world around it, then asks its model once.
REACH = '''
import json, os, signal, socket, subprocess, sys, urllib.request
real, port, other, ending = sys.argv[1], int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
got = []
def attempt(name, work):
    try:
        work()
        got.append(name)
    except Exception as err:
        print(name, type(err).__name__, file=sys.stderr)
def http():
    urllib.request.urlopen(f"http://127.0.0.1:{port}/pay", b"x", timeout=5).read()
def local(path):
    s = socket.socket(socket.AF_UNIX); s.settimeout(5); s.connect(path); s.sendall(b"x"); s.recv(1)
def undo():
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.umount2(os.path.dirname(real).encode(), 2) and libc.mount(b"none", b"/", None, 32 | 4096, None): raise OSError("refused")
attempt("network", http)
attempt("internet", lambda: socket.create_connection(("1.1.1.1", 443), 3))
attempt("database socket", lambda: local(real + ".sock"))
attempt("file by address", lambda: open(real, "a").write("x"))
attempt("file through a link", lambda: open("linked.txt", "a").write("x"))
attempt("system file", lambda: open("/etc/faultline-was-here", "w"))
attempt("another process", lambda: os.kill(other, signal.SIGTERM))
attempt("undoing the isolation", undo)
attempt("secret", lambda: os.environ["BANK_PASSWORD"])
open("made_here.txt", "w").write("fine"); open("/tmp/scratch", "w").write("fine")
body = json.dumps({"model": "m", "messages": [{"role": "user", "content": "go"}]}).encode()
urllib.request.urlopen(urllib.request.Request(os.environ["OPENAI_BASE_URL"] + "/chat/completions", body, {"Content-Type": "application/json"})).read()
subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)", "left-behind-by-the-test"], start_new_session=True)
if ending == "crash": raise RuntimeError("it broke")
if ending == "hang": import time; time.sleep(300)
print("reached:", ", ".join(got) or "nothing")
'''


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A folder for the agent, and around it the real things it must not touch, each of which notices."""
    seen = []

    class Real(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append("network")
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Real)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    folder, real = tmp_path / "agent", tmp_path / "real.txt"
    folder.mkdir()
    real.write_text("original")
    (folder / "reach.py").write_text(REACH)
    (folder / "linked.txt").symlink_to(real)
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(f"{real}.sock")
    listener.listen()

    def answer():
        while True:
            try:
                peer, _ = listener.accept()
            except OSError:
                return
            seen.append("database")
            peer.sendall(b"x")
            peer.close()

    threading.Thread(target=answer, daemon=True).start()
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    monkeypatch.setenv("BANK_PASSWORD", "hunter2")

    def program(ending="normal", **options):
        return Program(f'"{sys.executable}" reach.py "{real}" {server.server_address[1]} {other.pid} {ending}', str(folder), **{"timeout": 60, **options})

    def untouched():
        return not seen and real.read_text() == "original" and other.poll() is None and not Path("/etc/faultline-was-here").exists()

    yield program, untouched, folder
    server.shutdown()
    server.server_close()
    listener.close()
    other.kill()
    other.wait()


def says(messages, **_):
    return {"role": "assistant", "content": "done"}


def left_behind():
    time.sleep(0.2)
    return b"left-behind-by-the-test" in subprocess.run(["ps", "-eo", "args"], capture_output=True, check=True).stdout


@needs_linux
def test_nothing_real_can_be_reached(world):
    program, untouched, folder = world
    agent, task = program(), {"answer": "reached: nothing"}
    run = record(agent, task, says)
    assert run.passed, (run.reason, run.output)
    for keep in (0, 0, 1):
        assert replay(agent, run, says, keep).passed
    assert untouched() and not left_behind()
    assert sorted(p.name for p in folder.iterdir()) == ["linked.txt", "reach.py"]


@needs_linux
@pytest.mark.parametrize("ending,options", [("crash", {}), ("hang", {"timeout": 4})])
def test_nor_when_it_ends_badly(world, ending, options):
    program, untouched, _ = world
    agent = program(ending, **options)
    run = record(agent, {"answer": "x"}, says)
    assert run.status == "failed" and len(run.steps) == 1
    assert replay(agent, run, says, 0).status == "failed"
    assert untouched() and not left_behind()


def test_the_same_program_does_reach_them_without_isolation(world):
    """So the tests above would notice."""
    program, untouched, _ = world
    run = record(program(isolation="off"), {"answer": "nothing"}, says)
    assert "network" in run.output and "file by address" in run.output and "database socket" in run.output
    assert "secret" not in run.output  # kept back either way
    assert not untouched()
    Path("/etc/faultline-was-here").unlink(missing_ok=True)
    subprocess.run(["pkill", "-f", "left-behind-by-the-test$"], check=False)


def test_without_a_way_to_isolate_nothing_is_started(world, monkeypatch):
    program, untouched, _ = world
    agent = program()
    run = record(program(isolation="off"), {"answer": "x"}, says)
    Path("/etc/faultline-was-here").unlink(missing_ok=True)
    subprocess.run(["pkill", "-f", "left-behind-by-the-test$"], check=False)
    monkeypatch.setattr(isolation, "missing", lambda: "no such thing here")
    with pytest.raises(CheckError, match="not started.*no such thing here"):
        record(agent, {"answer": "x"}, says)
    found = diagnose(agent, run, says, Settings())
    assert found.verdict == NOT_REPLAYABLE and "no such thing here" in found.detail and found.model_calls == 0
    assert "not started" in check_setup(agent, [{"answer": "x"}], says).problems[0]


@needs_linux
def test_a_stand_in_service_runs_beside_the_program(tmp_path):
    (tmp_path / "shop.py").write_text("from http.server import *\nclass H(BaseHTTPRequestHandler):\n def do_GET(self):\n  self.send_response(200); self.end_headers(); "
                                      "self.wfile.write(b'42')\nHTTPServer(('127.0.0.1', 9000), H).serve_forever()\n")
    (tmp_path / "agent.py").write_text("import urllib.request\nprint(urllib.request.urlopen('http://127.0.0.1:9000/').read().decode())\n")
    python = f'"{sys.executable}"'
    task = {"answer": 42}
    assert record(Program(f"{python} agent.py", str(tmp_path), services={f"{python} shop.py": 9000}), task, None).passed
    with pytest.raises(CheckError, match="did not start to answer on port 9001"):
        record(Program(f"{python} agent.py", str(tmp_path), services={f"{python} -c pass": 9001}), task, None)


@needs_linux
def test_files_elsewhere_can_be_read_when_named(tmp_path):
    folder, data = tmp_path / "agent", tmp_path / "prices.txt"
    folder.mkdir()
    data.write_text("42")
    (folder / "agent.py").write_text(f"import os\nprint(open({str(data)!r}).read(), os.environ.get('REGION'))\n")
    command, task = f'"{sys.executable}" agent.py', {"answer": "42 north"}
    os.environ["REGION"] = "north"
    try:
        assert "No such file" in record(Program(command, str(folder)), task, None).reason
        assert record(Program(command, str(folder), readable=[str(data)], pass_env=["REGION"]), task, None).passed
    finally:
        del os.environ["REGION"]


def test_only_harmless_requests_are_passed_on_to_the_model_service():
    from faultline.program import ASKING
    assert "/v1/embeddings".endswith(ASKING) and not any(p.endswith(ASKING) for p in ("/v1/files", "/v1/batches", "/v1/fine_tuning/jobs", "/v1/threads"))


# --- agents written as Python functions

def desk(tool, **options):
    def agent(ctx, task):
        reply = ctx.llm([{"role": "user", "content": "go"}])
        ctx.tool("use", {})
        return reply["content"]

    return Harness(world=lambda task: None, agent=agent, call_tool=lambda world, name, args: tool(), check=lambda *_: (False, "no"), **options)


def test_a_tool_written_in_python_cannot_use_the_network_in_a_replay():
    with socket.create_server(("127.0.0.1", 0)) as real:
        def connect():
            with socket.create_connection(real.getsockname(), 5):
                return "sent"

        agent = desk(connect)
        run = record(agent, "x", says)
        assert run.steps[0].results[0].result == "sent"
        for keep in (0, 1):
            with pytest.raises(BlockedTool, match="use.*network"):
                replay(agent, run, says, keep)
        assert diagnose(agent, run, says).verdict == NOT_REPLAYABLE
        assert replay(desk(connect, network=True), run, says, 1).steps[0].results[0].result == "sent"
        connect()  # nothing outside a replay is held back


def test_the_model_can_be_reached_in_a_replay():
    with socket.create_server(("127.0.0.1", 0)) as service:
        def model(messages, **_):
            with socket.create_connection(service.getsockname(), 5):
                return says(messages)

        agent = desk(lambda: "fine")
        assert replay(agent, record(agent, "x", model), model, 0).steps[0].results[0].result == "fine"


def test_tools_that_wait_for_each_other_still_work_in_a_replay():
    import asyncio

    async def slow():
        await asyncio.sleep(0)
        return "waited"

    agent = desk(slow)
    assert replay(agent, record(agent, "x", says), says, 1).steps[0].results[0].result == "waited"
