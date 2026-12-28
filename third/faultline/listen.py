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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from .importers import from_messages, from_otel
from .trace import UNJUDGED, Run, Step, ToolResult, _arguments, action_key, canonical, text_of, tool_calls

DROP = {"host", "content-length", "connection", "accept-encoding", "transfer-encoding", "keep-alive", "proxy-connection"}
MAX_BODY = 64_000_000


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


class Recorder:
    """Puts single model calls together into runs."""

    def __init__(self, store, agent: str = "listened", keep: int = 2000):
        self.store, self.agent, self.keep = store, agent, keep
        self._traces: OrderedDict[str, list] = OrderedDict()
        self._open: OrderedDict[str, list[Run]] = OrderedDict()  # by everything said up to and including the last answer
        self._lock = threading.Lock()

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


class Stream:
    """Puts an answer that arrives in pieces back together."""

    def __init__(self):
        self.text, self.calls, self.usage, self.model = [], {}, {}, ""

    def line(self, raw: bytes) -> None:
        if not raw.startswith(b"data:") or raw[5:].strip() == b"[DONE]":
            return
        try:
            data = json.loads(raw[5:])
        except ValueError:
            return
        self.usage, self.model = data.get("usage") or self.usage, data.get("model") or self.model
        for choice in (data.get("choices") or [])[:1]:
            delta = choice.get("delta") or {}
            self.text.append(delta.get("content") or "")
            for part in delta.get("tool_calls") or []:
                call = self.calls.setdefault(part.get("index", 0), {"id": "", "function": {"name": "", "arguments": ""}})
                call["id"] = part.get("id") or call["id"]
                for key in ("name", "arguments"):
                    call["function"][key] += (part.get("function") or {}).get(key) or ""

    def message(self) -> dict:
        return {"content": "".join(self.text), "tool_calls": [self.calls[i] for i in sorted(self.calls)]}


def make_handler(recorder: Recorder, upstream: str, timeout: float = 600):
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
            self._forward(body, record=path.endswith("/chat/completions") and self.command == "POST")

        do_GET = do_POST = do_DELETE = _handle

        def _traces(self, body: bytes):
            if "json" not in (self.headers.get("Content-Type") or ""):
                return self._send(415, {"error": "send traces as JSON: set OTEL_EXPORTER_OTLP_PROTOCOL=http/json"})
            try:
                recorder.traces(json.loads(body))
            except (ValueError, KeyError, TypeError, AttributeError) as err:
                return self._send(400, {"error": f"these traces could not be read: {err}"})
            self._send(200, {})

        def _forward(self, body: bytes, record: bool):
            if not record and self.command == "POST" and self.path not in noted:
                noted.add(self.path)
                print(f"{self.path} is passed on but not recorded; only chat completions and traces are.", file=sys.stderr)
            tail = self.path[3:] if self.path.startswith("/v1") else self.path
            request = urllib.request.Request(upstream.rstrip("/") + tail, body or None, method=self.command, headers={
                k: v for k, v in self.headers.items() if k.lower() not in DROP})
            started = time.monotonic()
            try:
                reply = urllib.request.urlopen(request, timeout=timeout)
            except urllib.error.HTTPError as err:
                reply = err  # the agent should see the service's own answer
            except OSError as err:
                return self._send(502, {"error": {"message": f"the model service could not be reached: {err}"}})
            with reply:
                kind = reply.headers.get("Content-Type") or "application/json"
                self.send_response(reply.status)
                self.send_header("Content-Type", kind)
                for name in ("Retry-After", "x-request-id"):
                    if reply.headers.get(name):
                        self.send_header(name, reply.headers[name])
                self.end_headers()  # the end of the connection marks the end of the answer
                stream, whole = Stream(), b""
                for line in reply:
                    self.wfile.write(line)
                    self.wfile.flush()
                    if not record or reply.status != 200:
                        continue
                    if "event-stream" in kind:
                        stream.line(line)
                    else:
                        whole += line
            if record and reply.status == 200:
                try:
                    self._save(json.loads(body), stream, whole, int((time.monotonic() - started) * 1000))
                except Exception as err:  # recording must never disturb the agent
                    print(f"One answer could not be recorded: {type(err).__name__}: {err}", file=sys.stderr)

        def _save(self, asked: dict, stream: Stream, whole: bytes, ms: int):
            if whole:
                data = json.loads(whole)
                message, usage, model = data["choices"][0]["message"], data.get("usage") or {}, data.get("model")
            else:
                message, usage, model = stream.message(), stream.usage, stream.model
            recorder.add(asked["messages"], message, asked.get("tools"), asked.get("model") or model or "", ms,
                         usage.get("completion_tokens") or 0, usage.get("prompt_tokens") or 0)

    return Handler


def listen(store, upstream: str, port: int = 8322, agent: str = "listened") -> None:
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(Recorder(store, agent), upstream))
    address = f"http://127.0.0.1:{server.server_address[1]}/v1"
    print(f"Point your agent at {address} instead of {upstream}, for example with\n\n  OPENAI_BASE_URL={address}\n\n"
          "and use it as always. Its key passes through and is not saved. Every conversation becomes a run.\n"
          "Press Ctrl+C to stop, then `faultline ui` to look at the runs.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
