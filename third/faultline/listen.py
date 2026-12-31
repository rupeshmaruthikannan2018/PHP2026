"""`faultline listen`: record an agent as it is, by changing only the address it calls its model at.

The agent talks to this address, every request is passed on to the real
service and the answer is passed back, while a copy is saved. Requests that
continue the same conversation become the steps of one run. Keys pass through
and are never saved. OpenTelemetry traces in JSON are accepted as well.
"""
from __future__ import annotations

import json
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from .dialects import Responses, spoken_at, stream_events
from .importers import from_messages, from_otel
from .rules import broken_rules
from .trace import UNJUDGED, Run, Step, ToolResult, action_key, canonical, mark, text_of, tool_calls

DROP = {"host", "content-length", "connection", "accept-encoding", "transfer-encoding", "keep-alive", "proxy-connection"}
MAX_BODY = 64_000_000
TRIES = 6  # as in Guarded: then the last answer goes through


def _same(message: dict) -> str:
    """Identifies a message even if a client sends it back with small changes, such as null for an empty text."""
    return canonical([message.get("role"), text_of(message).strip(), action_key(message) if tool_calls(message) else "",
                      message.get("tool_call_id") or ""])


def _plain(response: dict) -> dict:
    out = {"role": "assistant", "content": response.get("content") or ""}
    if response.get("tool_calls"):
        out["tool_calls"] = [{"id": c.get("id") or "", "type": "function", "function": {
            "name": c["function"].get("name") or "", "arguments": c["function"].get("arguments") or "{}"}} for c in response["tool_calls"]]
    return out


class Sampled:
    """A store that keeps a share of the runs, and only without what a redactor finds.

    Every run has the same chance, whatever became of it, so pass rates stay
    right; rare failures are missed as often as everything else.
    """

    def __init__(self, store, share: float = 1.0, redactor=None):
        self.store, self.share, self.redactor = store, share, redactor

    def __getattr__(self, name):
        return getattr(self.store, name)

    def add(self, *runs: Run) -> None:
        for run in runs:
            if int(mark(run.id), 16) >= self.share * 16 ** 16:  # by its name, so that every step of a run is treated alike
                continue
            if self.redactor:
                run = self.redactor.run(run)
            if self.share < 1:
                run = replace(run, made={**run.made, "share": self.share})
            self.store.add(run)


class Recorder:
    """Puts single model calls together into runs."""

    def __init__(self, store, agent: str = "listened", keep: int = 2000, suffix: str = ""):
        self.store, self.agent, self.keep, self.suffix = store, agent, keep, suffix
        self._traces: OrderedDict[str, list] = OrderedDict()
        self._open: OrderedDict[str, list[Run]] = OrderedDict()  # by everything said up to and including the last answer
        self._said: OrderedDict[str, list[dict]] = OrderedDict()  # by answer id, for agents that then only send what is new
        self._lock = threading.Lock()

    def read(self, dialect, asked: dict) -> tuple[list[dict], list[dict]]:
        with self._lock:
            before = self._said.get(asked.get("previous_response_id") or "")
        return dialect.read(asked, before, strict=False)[:2]

    def exchange(self, dialect, asked: dict, answer: dict, ms: int = 0) -> Run:
        """Save one request with the answer it got, in the dialect they were spoken in."""
        messages, tools = self.read(dialect, asked)
        message, read, written = dialect.heard(answer)
        run = self.add(messages, message, tools, (asked.get("model") or answer.get("model") or "") + self.suffix, ms, written, read)
        if answer.get("object") == "response":
            with self._lock:
                self._said[answer["id"]] = [*(messages[1:] if asked.get("instructions") else messages), _plain(message)]
                while len(self._said) > self.keep:
                    self._said.popitem(last=False)
        return run

    def add(self, messages: list[dict], response: dict, tools: list[dict] | None = None, model: str = "",
            ms: int = 0, tokens: int = 0, tokens_in: int = 0) -> Run:
        response = _plain(response)
        with self._lock:
            run = self._continued(messages) or self._known_history(messages, tools)
            step = Step(messages=messages, response=response, tools=tools or [], ms=ms, tokens=tokens, tokens_in=tokens_in)
            step.results = [ToolResult(name, args, "") for name, args in tool_calls(response)]
            run.steps.append(step)
            run.model = model or run.model
            run.output = response["content"] or run.output
            key = canonical([_same(m) for m in [*messages, response]])
            self._open.setdefault(key, []).append(run)
            self._open.move_to_end(key)
            while len(self._open) > self.keep:
                self._open.popitem(last=False)
            self.store.add(run)
            return run

    def traces(self, data: dict) -> None:
        """OpenTelemetry sends a trace in parts, so what came before is kept and read again with the new part."""
        with self._lock:
            touched = set()
            for resource in data.get("resourceSpans", []):
                for scope in resource.get("scopeSpans", []):
                    for span in scope.get("spans", []):
                        self._traces.setdefault(span["traceId"], []).append(span)
                        touched.add(span["traceId"])
            while len(self._traces) > self.keep:
                self._traces.popitem(last=False)
            spans = [s for t in touched for s in self._traces.get(t, [])]
            self.store.add(*from_otel({"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}))

    def _continued(self, messages: list[dict]) -> Run | None:
        last = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].get("role") == "assistant"), None)
        if last is None:
            return None
        key = canonical([_same(m) for m in messages[:last + 1]])
        waiting = self._open.get(key)
        if not waiting:
            return None
        run = waiting.pop()
        if not waiting:
            del self._open[key]
        self._results(run.steps[-1], messages[last + 1:])
        return run

    def _known_history(self, messages: list[dict], tools) -> Run:
        """A run whose beginning was not seen here, rebuilt from what the request repeats of it."""
        first = next((text_of(m) for m in messages if m.get("role") == "user"), "")
        run = from_messages(messages, task=first, tools=tools)
        run.status, run.source, run.agent = UNJUDGED, "listened", self.agent
        return run

    @staticmethod
    def _results(step: Step, after: list[dict]) -> None:
        answers = {m.get("tool_call_id"): text_of(m) for m in after if m.get("role") == "tool"}
        for call, result in zip(step.response.get("tool_calls") or [], step.results):
            result.result = answers.get(call["id"], result.result)


def _answer(dialect, lines: list[bytes], kind: str) -> dict:
    return dialect.joined(stream_events(lines)) if "event-stream" in kind else json.loads(b"".join(lines))


def _with_note(dialect, body: bytes, note: str) -> bytes:
    """The same request, with a last word that only the model sees."""
    asked, said = json.loads(body), {"role": "user", "content": note}
    key = "input" if dialect is Responses else "messages"
    before = asked.get(key) or []
    asked[key] = [*([{"role": "user", "content": before}] if isinstance(before, str) else before), said]
    return json.dumps(asked).encode()


def make_handler(recorder: Recorder, upstream: str, timeout: float = 600, rules: list | tuple = (), explain: bool = False):
    noted: set[str] = set()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code: int, body: dict):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _handle(self):
            port = self.server.server_address[1]
            origin = self.headers.get("Origin")
            if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}") or origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost"):
                return self._send(403, {"error": {"message": "this address only answers programs on this computer"}})
            size = int(self.headers.get("Content-Length") or 0)
            if size > MAX_BODY:
                return self._send(413, {"error": {"message": "the request is too large"}})
            body, path = self.rfile.read(size), self.path.split("?")[0].rstrip("/")
            if path == "/v1/traces":
                return self._traces(body)
            self._forward(body, spoken_at(path) if self.command == "POST" else None)

        do_GET = do_POST = do_DELETE = _handle

        def _traces(self, body: bytes):
            if "json" not in (self.headers.get("Content-Type") or ""):
                return self._send(415, {"error": "send traces as JSON: set OTEL_EXPORTER_OTLP_PROTOCOL=http/json"})
            try:
                recorder.traces(json.loads(body))
            except (ValueError, KeyError, TypeError, AttributeError) as err:
                return self._send(400, {"error": f"these traces could not be read: {err}"})
            self._send(200, {})

        def _forward(self, body: bytes, dialect):
            if not dialect and self.command == "POST" and self.path not in noted:
                noted.add(self.path)
                print(f"{self.path} is passed on but not recorded; only conversations and traces are.", file=sys.stderr)
            tail = self.path[3:] if self.path.startswith("/v1") else self.path
            asked, started = body, time.monotonic()
            for left in reversed(range(TRIES if dialect and rules else 1)):
                request = urllib.request.Request(upstream.rstrip("/") + tail, asked or None, method=self.command, headers={
                    k: v for k, v in self.headers.items() if k.lower() not in DROP})
                try:
                    reply = urllib.request.urlopen(request, timeout=timeout)
                except urllib.error.HTTPError as err:
                    reply = err  # the agent should see the service's own answer
                except OSError as err:
                    return self._send(502, {"error": {"message": f"the model service could not be reached: {err}"}})
                with reply:
                    kind = reply.headers.get("Content-Type") or "application/json"
                    lines = iter(reply)
                    if dialect and rules and reply.status == 200:
                        lines = list(reply)  # with rules, an answer is looked at before the agent sees any of it
                        if left and (note := self._broken(dialect, body, lines, kind)) is not None:
                            asked = _with_note(dialect, body, note) if explain else body
                            continue
                    pieces = self._pass_on(reply, kind, lines, keep=dialect and reply.status == 200)
                break
            if pieces:
                try:
                    recorder.exchange(dialect, json.loads(body), _answer(dialect, pieces, kind), int((time.monotonic() - started) * 1000))
                except Exception as err:  # recording must never disturb the agent
                    print(f"One answer could not be recorded: {type(err).__name__}: {err}", file=sys.stderr)

        def _pass_on(self, reply, kind: str, lines, keep: bool) -> list[bytes]:
            self.send_response(reply.status)
            self.send_header("Content-Type", kind)
            for name in ("Retry-After", "x-request-id", "request-id"):
                if reply.headers.get(name):
                    self.send_header(name, reply.headers[name])
            self.end_headers()  # the end of the connection marks the end of the answer
            pieces: list[bytes] = []
            for line in lines:
                self.wfile.write(line)
                self.wfile.flush()
                if keep:
                    pieces.append(line)
            return pieces

        def _broken(self, dialect, body: bytes, lines: list[bytes], kind: str) -> str | None:
            """The rules this answer breaks, in words, or None if it may go through."""
            try:
                messages = recorder.read(dialect, json.loads(body))[0]
                message = _plain(dialect.heard(_answer(dialect, lines, kind))[0])
            except Exception as err:  # what cannot be read cannot be judged either
                print(f"The rules could not look at one answer: {type(err).__name__}: {err}", file=sys.stderr)
                return None
            broken = broken_rules(rules, messages, message)
            if broken:
                print(f"Asked again: {' '.join(r.text for r in broken)}", file=sys.stderr)
            return " ".join(dict.fromkeys(r.text for r in broken)) if broken else None

    return Handler


def listen(store, upstream: str, port: int = 8322, agent: str = "listened", rules: list | tuple = (), explain: bool = False) -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(Recorder(store, agent, suffix=" with rules" if rules else ""), upstream, rules=rules, explain=explain))
    address = f"http://127.0.0.1:{server.server_address[1]}/v1"
    print(f"Point your agent at {address} instead of {upstream}, for example with\n\n  OPENAI_BASE_URL={address}\n\n"
          "and use it as always. Its key passes through and is not saved. Every conversation becomes a run.\n"
          "Press Ctrl+C to stop, then `faultline ui` to look at the runs.", flush=True)
    if rules:
        print(f"{len(rules)} rules are switched on. An answer that breaks one is asked for again, up to {TRIES} times.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
