"""Record and replay an agent as it is: any program, in any language, that is started by a command.

The program runs in a fresh copy of its folder. The address where it looks for
its model points to a small server that belongs to this one run, which answers
earlier requests from the recording and asks the model from there on. So the
program itself is what gets repeated, tools and all, and needs no change.

It is kept apart while it runs (see isolation.py): it can write only to that
copy, and reach nothing over the network but its model.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
import weakref
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import isolation
from .dialects import Messages, Unsupported, error, spoken_at
from .model import any_model
from .replay import BlockedTool, CheckError, Context, Harness, _Stop
from .trace import ToolResult, canonical, mark, text_of, tool_calls

HERE = "/sandbox"  # what the model sees instead of the folder's real address, which is new in every replay
ASKING = ("/embeddings", "/completions", "/rerank", "/moderations", "/tokenize", "/detokenize")  # what only computes, and leaves nothing behind
OWN = ("faultline.db", "faultline.db-wal", "faultline.db-shm", "__pycache__")


class ProgramFailed(RuntimeError):
    """The agent's program ended with an error. That is the agent's failure, not Faultline's."""


def fill(text: str, values: dict) -> str:
    """Put values in place of {names}. Braces around anything else are left alone."""
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m[1], m[0]), text)


def values_of(task: Any) -> dict[str, str]:
    """What a command may refer to: {task}, and every part of a task that has parts."""
    def text(value):
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    parts = {k: text(v) for k, v in task.items()} if isinstance(task, dict) else {}
    return {"task": text(task), **parts}


def says(output: str, wanted: Any) -> bool:
    """Whether an answer contains what was wanted. 84 is not found in 184, but is in "84.00"."""
    if isinstance(wanted, list):
        return all(says(output, w) for w in wanted)
    plain = re.sub(r"(?<=\d),(?=\d{3})", "", output).casefold()
    text = str(wanted).strip().casefold()
    try:
        number = float(text.replace(",", ""))
    except ValueError:
        return re.search(rf"(?<!\w){re.escape(text)}(?!\w)", plain) is not None
    return any(abs(float(n) - number) < 1e-9 for n in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?", plain))


def last_line(text: str) -> str:
    """Where programs usually say what went wrong."""
    return next((line.strip()[:400] for line in reversed(text.splitlines()) if line.strip()), "")


class Folder:
    """A fresh copy of the agent's folder, removed when nobody needs it any more."""

    def __init__(self, source: Path | None, skip: tuple[str, ...] = ()):
        self.top = Path(os.path.realpath(tempfile.mkdtemp(prefix="faultline-")))
        self.path = self.top / "work"
        weakref.finalize(self, shutil.rmtree, self.top, ignore_errors=True)
        if source:
            shutil.copytree(source, self.path, symlinks=True, ignore=shutil.ignore_patterns(*OWN, *skip))
        else:
            self.path.mkdir()

    def leaving(self) -> dict[str, str]:
        """Links in the folder that point out of it, and where to."""
        out = {}
        for place, folders, files in os.walk(self.path):
            for name in (*folders, *files):
                at = os.path.join(place, name)
                target = os.path.realpath(at) if os.path.islink(at) else str(self.path)
                if target != str(self.path) and not target.startswith(f"{self.path}{os.sep}") and os.path.exists(target):
                    out[os.path.relpath(at, self.path)] = target
        return out

    def state(self) -> dict:
        return {str(p.relative_to(self.path)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(self.path.rglob("*")) if p.is_file() and not p.is_symlink()}


def _swap(value: Any, old: str, new: str) -> Any:
    if isinstance(value, str):
        return value.replace(json.dumps(old)[1:-1], json.dumps(new)[1:-1]).replace(old, new)
    if isinstance(value, dict):
        return {k: _swap(v, old, new) for k, v in value.items()}
    return [_swap(v, old, new) for v in value] if isinstance(value, list) else value


def _end(process: subprocess.Popen) -> None:
    """Stop a program and everything it started."""
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True, check=False)
    except (ProcessLookupError, PermissionError):
        pass
    process.wait()


_running: set["Line"] = set()


def stop_all() -> None:
    """End every program that is running, when Faultline itself is stopped. Their runs are not kept."""
    for line in list(_running):
        line.interrupted = True
        line.stop()


class Line:
    """Everything one running program says to its model."""

    def __init__(self, program: "Program", ctx: Context):
        self.program, self.ctx = program, ctx
        self.real = str(ctx.world.path)
        self.problem: Exception | None = None
        self.interrupted = False
        self.over = threading.Event()
        self.process: subprocess.Popen | None = None
        self._told: dict[str, list[dict]] = {}  # by answer id: the conversation up to it, for programs that only send what is new
        self._ids: dict[str, tuple[Any, int]] = {}
        self._count = 0
        self._lock = threading.Lock()

    def stop(self, problem: Exception | None = None) -> None:
        self.problem = self.problem or problem
        self.over.set()
        if self.process:
            _end(self.process)

    def ask(self, dialect, body: dict) -> dict:
        ctx = self.ctx
        body = _swap(body, self.real, HERE)
        before = self._told.get(body.get("previous_response_id") or "")
        if body.get("previous_response_id") and before is None:
            raise Unsupported("the earlier answer it refers to was not given in this run")
        messages, tools, params = dialect.read(body, before)
        if any_model(ctx.model) and body.get("model"):
            params["model"] = body["model"]
        self._results(messages)
        reply = ctx.llm(messages, tools or None, **params)
        step = ctx._mine.step
        index = next(i for i, s in enumerate(ctx.steps) if s is step)
        if ctx.recorded and self.program.irreversible & {name for name, _ in tool_calls(reply)}:
            err = BlockedTool("the program would do something that cannot be undone, so the replay stops here")
            ctx.stopped = ctx.stopped or err
            raise _Stop
        # Services give every call its own id. These depend only on what was asked, so a replay gives the same ones.
        mark = hashlib.sha256(canonical(ctx.harness.blur(messages)).encode()).hexdigest()[:12]
        reply = {**reply, **({"tool_calls": [{**c, "id": f"call_{mark}{i}"} for i, c in enumerate(reply["tool_calls"])]} if reply.get("tool_calls") else {})}
        with self._lock:
            self._count += 1
            number = self._count
            step.results = step.results or [ToolResult(name, args, "") for name, args in tool_calls(reply)]
            for i, call in enumerate(reply.get("tool_calls") or []):
                self._ids[call["id"]] = (step, i)
            conversation = messages[1:] if dialect.path == "/responses" and body.get("instructions") else messages
            self._told[f"resp_{number}"] = [*conversation, reply]
        spent = ctx.recorded[index] if step.replayed and index < len(ctx.recorded) else step
        return _swap(dialect.write(reply, body, number, (spent.tokens_in, spent.tokens)), HERE, self.real)

    def _results(self, messages: list[dict]) -> None:
        """The program carries its tools out itself. What came of it is seen in what it says next."""
        with self._lock:
            for message in messages:
                known = self._ids.get(message.get("tool_call_id") or "")
                if message.get("role") == "tool" and known and not known[0].results[known[1]].result:
                    known[0].results[known[1]].result = text_of(message)


def _handler(line: Line):
    program = line.program

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _send(self, code: int, body: dict | bytes, kind: str = "application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _handle(self):
            try:
                self._answer()
            except (BrokenPipeError, ConnectionResetError):
                pass  # the program was stopped, or gave up waiting

        do_GET = do_POST = do_DELETE = _handle

        def _answer(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            port = self.server.port
            if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}") or self.headers.get("Origin"):
                return self._send(403, {"error": {"message": "this address only answers the program being recorded"}})
            dialect = spoken_at(self.path)
            if self.command != "POST" or dialect is None:
                return self._other(raw)
            try:
                body = json.loads(raw)
                answer = line.ask(dialect, body)
            except _Stop:
                return line.stop()
            except Unsupported as err:
                line.stop(CheckError(f"this agent cannot be recorded as a program: {err}"))
                return
            except (ValueError, KeyError, TypeError, AttributeError) as err:
                return self._send(400, error(dialect, f"this request could not be read: {type(err).__name__}: {err}"))
            if not body.get("stream"):
                return self._send(200, answer)
            out = []
            for kind, data in dialect.pieces(answer, body):
                out.append((f"event: {kind}\n" if kind else "") + f"data: {data if isinstance(data, str) else json.dumps(data)}\n\n")
            self._send(200, "".join(out).encode(), "text/event-stream")

        def _other(self, raw: bytes):
            """Requests that are not a conversation, such as embeddings, go to the real service. They are not steps."""
            path = self.path.split("?")[0]
            if path.endswith("/messages/count_tokens"):
                return self._send(200, {"input_tokens": len(raw) // 4})
            if path.endswith("/models"):
                return self._send(200, {"object": "list", "data": []})
            if not program.url or not path.endswith(ASKING):
                return self._send(404, error(Messages if "/messages" in path else None, f"{path} is not available while recording"))
            headers = {"Content-Type": self.headers.get("Content-Type") or "application/json"}
            if program.key_env and os.environ.get(program.key_env):
                headers["Authorization"] = f"Bearer {os.environ[program.key_env]}"
            tail = self.path[3:] if self.path.startswith("/v1") else self.path
            request = urllib.request.Request(program.url.rstrip("/") + tail, raw or None, headers, method=self.command)
            try:
                with urllib.request.urlopen(request, timeout=120) as reply:
                    self._send(200, reply.read(), reply.headers.get("Content-Type") or "application/json")
            except urllib.error.HTTPError as err:
                self._send(err.code, err.read())
            except OSError as err:
                self._send(502, {"error": {"message": f"the model service could not be reached: {err}"}})

    return Handler


class _Server(ThreadingHTTPServer):
    """Answers one program: at a port of this machine, or at a file that only its private space can reach."""
    daemon_threads = True

    def __init__(self, line: Line, file: str | None):
        self.address_family = socket.AF_UNIX if file else socket.AF_INET
        super().__init__(file or ("127.0.0.1", 0), _handler(line))
        self.port = isolation.PORT if file else self.server_address[1]
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def server_bind(self):
        self.socket.bind(self.server_address)
        self.server_address = self.socket.getsockname()


class Program(Harness):
    """An agent described by the command that starts it.

    command        such as "python my_agent.py {task}"; {task}, or {name} for a
                   part of the task, is filled in, and {url} is the model's address
    folder         copied for every run; {names} work here too
    check          a command that succeeds if the agent did, such as "pytest -q".
                   Without one, the task's "answer" must be in what the program prints.
    irreversible   tools a replay must never let the program use again
    keep           files put back as they were before the check, such as the tests
    env            more environment variables, where {url} may be used as well
    pass_env       variables of your own environment it may see; the rest may be secret and is kept back
    isolation      "on": it can change nothing but its copy of the folder and has no network.
                   "off": it can do whatever you can, again in every replay
    readable       files and folders outside its folder that it may read
    services       stand-ins to start beside it, such as {"python fake_api.py": 9000}, each with
                   the port it answers on
    """

    def __init__(self, command: str, folder: str | None = None, check: str | None = None, name: str = "",
                 irreversible=(), ignore=(), keep=(), skip=(), env: dict | None = None, timeout: float = 600,
                 url: str | None = None, key_env: str | None = None, max_steps: int = 60,
                 isolation: str = "on", readable=(), services: dict | None = None, pass_env=()):
        if isolation not in ("on", "off"):
            raise SystemExit(f'isolation is "on" or "off", not {isolation!r}')
        self.isolated, self.readable, self.pass_env = isolation == "on", tuple(readable), tuple(pass_env)
        self.services = [(self._split(words, folder), int(port)) for words, port in (services or {}).items()]
        if self.services and not self.isolated:
            raise SystemExit("services are started inside the program's private space, so they need isolation")
        self.command, self.folder, self.verify = self._split(command, folder), folder, check and self._split(check, folder)
        self.keep, self.skip, self.env, self.timeout, self.url, self.key_env = tuple(keep), tuple(skip), dict(env or {}), timeout, url, key_env
        words = [w for w in self.command if "{" not in w and not w.startswith("-")]
        super().__init__(world=self._world, agent=self._run, call_tool=self._no_tool, check=self._check, irreversible=frozenset(irreversible),
                         name=name or Path(words[-1] if words else "agent").stem, max_steps=max_steps, ignore=tuple(ignore),
                         network=True,  # for this side, which only talks to the model
                         sees_clock=True)

    @staticmethod
    def _split(command: str, folder: str | None) -> list[str]:
        """The words of a command. A file that is only where Faultline was started gets its full address."""
        words = shlex.split(command)
        if not words:
            raise SystemExit("the command that starts the agent is empty")
        inside = Path(folder) if folder and "{" not in folder else None
        return [w if inside and (inside / w).exists() or "{" in w or not Path(w).is_file() else os.path.abspath(w) for w in words]

    def _source(self, task: Any) -> Path | None:
        if not self.folder:
            return None
        source = Path(fill(self.folder, values_of(task)))
        if not source.is_dir():
            raise CheckError(f"there is no folder {source}")
        return source

    def _world(self, task: Any) -> Folder:
        if self.isolated and (why := isolation.missing()):
            raise CheckError(f"this program was not started, because it cannot be kept away from real systems here: {why}. "
                             'If nothing it does outside its folder matters, allow that with "isolation": "off"')
        return Folder(self._source(task), self.skip)

    def about(self, world: Folder) -> dict:
        return {"command": shlex.join(self.command), "check": self.verify and shlex.join(self.verify), "files": mark(world.state()),
                "isolation": "on" if self.isolated else "off", "variables": sorted({*self.env, *self.pass_env})}

    @staticmethod
    def _no_tool(world, name, args):
        raise NotImplementedError("the program carries out its own tools")

    def _environment(self, values: dict) -> dict:
        local = "127.0.0.1,localhost"
        env = {**isolation.plain_environment(self.pass_env), "PYTHONHASHSEED": "0", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "FAULTLINE_TASK": values["task"]}
        if self.key_env:
            env.pop(self.key_env, None)  # the program does not need the key: this side asks the model
        if self.isolated:
            env.pop("TMPDIR", None)  # it has an empty /tmp of its own
        for key in ("no_proxy", "NO_PROXY"):
            env[key] = f"{env[key]},{local}" if env.get(key) else local
        if "url" in values:
            env |= {"OPENAI_BASE_URL": values["url"], "OPENAI_API_BASE": values["url"], "ANTHROPIC_BASE_URL": values["url"].removesuffix("/v1"),
                    "OPENAI_API_KEY": "not-needed", "ANTHROPIC_API_KEY": "not-needed"}
        return env | {k: fill(str(v), values) for k, v in self.env.items()}

    def _start(self, words: list[str], values: dict, world: Folder, out, err, model: str | None = None) -> subprocess.Popen:
        words = [fill(w, values) for w in words]
        env, folder = self._environment(values), str(world.path)
        if self.isolated:
            if not (os.path.exists(world.path / words[0]) if os.sep in words[0] else shutil.which(words[0])):
                raise CheckError(f"{words[0]!r} could not be started: there is no such program")
            process, listen = isolation.start(words, folder, env, [folder], [*self.readable, *world.leaving().values()], out, err, model,
                                              [([fill(w, values) for w in s], port) for s, port in self.services])
            process.listen = listen
            return process
        try:
            return subprocess.Popen(words, cwd=world.path, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                    start_new_session=os.name == "posix")
        except OSError as problem:
            raise CheckError(f"{words[0]!r} could not be started: {problem}") from None

    def _run(self, ctx: Context, task: Any) -> str:
        ctx.many_threads = True
        line = Line(self, ctx)
        _running.add(line)
        way = str(ctx.world.top / "model") if self.isolated else None
        server = _Server(line, way)
        try:
            values = {**values_of(task), "url": f"http://127.0.0.1:{server.port}/v1"}
            with open(ctx.world.top / "out", "w+b") as out, open(ctx.world.top / "err", "w+b") as err:
                line.process = process = self._start(self.command, values, ctx.world, out, err, way)
                if line.over.is_set():  # a request was refused before this side knew the program
                    _end(process)
                try:
                    process.wait(self.timeout)
                    late = False
                except subprocess.TimeoutExpired:
                    late = True
                line.stop()  # also what it left running
                self._refused(process)
                if line.interrupted:
                    raise KeyboardInterrupt
                if ctx.stopped:
                    raise _Stop
                if line.problem:
                    raise line.problem
                said, complained = (_swap(self._read(f), line.real, HERE) for f in (out, err))
            if late:
                raise ProgramFailed(f"it did not finish within {self.timeout:g} seconds")
            if process.returncode:
                raise ProgramFailed(f"exit code {process.returncode}: {last_line(complained or said)}")
            return said.strip()
        finally:
            _running.discard(line)
            server.shutdown()
            server.server_close()

    @staticmethod
    def _refused(process: subprocess.Popen) -> None:
        listen = getattr(process, "listen", None)
        if listen is not None and (why := isolation.refusal(listen)):
            raise CheckError(f"the program could not be started: {why}")

    @staticmethod
    def _read(file) -> str:
        file.seek(0)
        return file.read().decode("utf-8", errors="replace").replace("\r\n", "\n")

    def _check(self, world: Folder, task: Any, output: str) -> tuple[bool, str]:
        if self.verify is None:
            if not isinstance(task, dict) or "answer" not in task:
                raise CheckError('say how to tell whether a run went well: a "check" command, or an "answer" in every task')
            good = says(output, task["answer"])
            return good, "" if good else f"the answer should be {values_of(task)['answer']}"
        source = self._source(task)
        for name in self.keep if source else ():
            now, then = world.path / name, source / name
            if now.is_dir() and not now.is_symlink():
                shutil.rmtree(now)
            elif now.exists() or now.is_symlink():
                now.unlink()
            if then.is_dir():
                shutil.copytree(then, now, symlinks=True)
            elif then.exists():
                now.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(then, now)
        values = {**values_of(task), "output": output}
        with open(world.top / "check", "w+b") as said:
            process = self._start(self.verify, values, world, said, subprocess.STDOUT)
            try:
                process.wait(self.timeout)
            except subprocess.TimeoutExpired:
                return False, f"the check did not finish within {self.timeout:g} seconds"
            finally:
                _end(process)
            self._refused(process)
            text = _swap(self._read(said), str(world.path), HERE).strip()
        if process.returncode in (126, 127):
            raise CheckError(f"the check could not be run: {text[-400:]}")
        return process.returncode == 0, "" if process.returncode == 0 else last_line(text) or f"the check ended with {process.returncode}"
