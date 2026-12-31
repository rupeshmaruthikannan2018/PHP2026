"""Read runs recorded by other tools, and write them for other tools.

Understood are a plain OpenAI-style conversation, and OTLP JSON spans in the
words of OpenTelemetry's GenAI conventions or of OpenInference, which Phoenix
and Arize use. Written are GenAI spans, with what they have no word for beside
them under ``faultline.``, so that nothing is lost when they are read again.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .trace import FAILED, PASSED, UNJUDGED, VERSION, Run, Step, ToolResult, _arguments, text_of


def from_messages(messages: list[dict], passed: bool | None = None, reason: str = "", task: Any = None,
                  tools: list[dict] | None = None, **meta) -> Run:
    """Split one finished conversation into steps, one per assistant message.

    Without ``passed`` the run counts as failed only if a reason says why.
    """
    status = {True: PASSED, False: FAILED, None: FAILED if reason else UNJUDGED}[passed]
    run = Run(task=task if task is not None else next(
        (m.get("content") for m in messages if m.get("role") == "user"), ""),
        status=status, reason=reason, source="imported", **meta)
    pending: dict[str, ToolResult] = {}
    for i, message in enumerate(messages):
        if message.get("role") == "assistant":
            run.steps.append(Step(messages=messages[:i], response=message, tools=tools or []))
            pending = {}
            for call in message.get("tool_calls") or []:
                result = ToolResult(call["function"]["name"], _arguments(call["function"].get("arguments")), "")
                pending[call.get("id", "")] = result
                run.steps[-1].results.append(result)
        elif message.get("role") == "tool" and message.get("tool_call_id", "") in pending:
            pending[message.get("tool_call_id", "")].result = str(message.get("content", ""))
    return run


def _value(value: dict) -> Any:
    for kind, raw in value.items():
        if kind == "arrayValue":
            return [_value(v) for v in raw.get("values", [])]
        if kind == "kvlistValue":
            return {kv["key"]: _value(kv["value"]) for kv in raw.get("values", [])}
        return int(raw) if kind == "intValue" else raw
    return None


def _otel_messages(raw: Any) -> list[dict]:
    out = []
    for message in json.loads(raw) if isinstance(raw, str) else raw or []:
        text, calls = [], []
        for part in message.get("parts", []):
            kind = part.get("type")
            if kind == "text":
                text.append(str(part.get("content", "")))
            elif kind == "tool_call":
                args = part.get("arguments", {})
                calls.append({"id": part.get("id") or "", "type": "function", "function": {
                    "name": part.get("name", ""), "arguments": args if isinstance(args, str) else json.dumps(args)}})
            elif kind == "tool_call_response":
                answer = part.get("response", part.get("result", ""))
                out.append({"role": "tool", "tool_call_id": part.get("id") or "",
                            "content": answer if isinstance(answer, str) else json.dumps(answer)})
        if text or calls:
            item = {"role": message.get("role", "user"), "content": "\n".join(text)}
            if calls:
                item["tool_calls"] = calls
            out.append(item)
    return out


def _nested(attrs: dict, start: str) -> list[dict]:
    """OpenInference writes lists as names: ``llm.input_messages.0.message.role`` and so on."""
    items: dict[int, dict] = {}
    for key, value in attrs.items():
        if found := re.match(re.escape(start) + r"\.(\d+)\.(.+)", key):
            items.setdefault(int(found[1]), {})[found[2]] = value
    return [items[i] for i in sorted(items)]


def _open_messages(attrs: dict, start: str) -> list[dict]:
    out = []
    for item in _nested(attrs, start):
        text = item.get("message.content")
        if text is None:
            text = "\n".join(str(p["message_content.text"]) for p in _nested(item, "message.contents") if "message_content.text" in p)
        message = {"role": item.get("message.role", "user"), "content": str(text)}
        calls = [{"id": c.get("tool_call.id") or f"call_{i}", "type": "function", "function": {
            "name": c.get("tool_call.function.name", ""), "arguments": c.get("tool_call.function.arguments") or "{}"}}
            for i, c in enumerate(_nested(item, "message.tool_calls"))]
        if calls:
            message["tool_calls"] = calls
        if item.get("message.tool_call_id"):
            message["tool_call_id"] = item["message.tool_call_id"]
        out.append(message)
    return out


def _chat(attrs: dict) -> dict | None:
    """What one span says about a model call, in either vocabulary."""
    def parsed(name, usual):
        value = attrs.get(name)
        return usual if value is None else json.loads(value) if isinstance(value, str) else value

    if attrs.get("gen_ai.output.messages"):
        system = parsed("gen_ai.system_instructions", None)
        return {"messages": _otel_messages([{"role": "system", "parts": system}] if system else []) + _otel_messages(attrs.get("gen_ai.input.messages")),
                "replies": _otel_messages(attrs["gen_ai.output.messages"]), "tools": parsed("faultline.tools", None) or [
                    t if "function" in t else {"type": "function", "function": {k: v for k, v in t.items() if k != "type"}}
                    for t in parsed("gen_ai.tool.definitions", [])],
                "model": attrs.get("gen_ai.response.model") or attrs.get("gen_ai.request.model", ""),
                "in": attrs.get("gen_ai.usage.input_tokens"), "out": attrs.get("gen_ai.usage.output_tokens")}
    if replies := _open_messages(attrs, "llm.output_messages"):
        return {"messages": _open_messages(attrs, "llm.input_messages"), "replies": replies, "model": attrs.get("llm.model_name", ""),
                "tools": [json.loads(t["tool.json_schema"]) for t in _nested(attrs, "llm.tools") if "tool.json_schema" in t],
                "in": attrs.get("llm.token_count.prompt"), "out": attrs.get("llm.token_count.completion")}
    return None


def from_otel(data: dict, notes: list[str] | None = None) -> list[Run]:
    """One run per trace. OpenTelemetry does not say whether the task succeeded,
    so a trace counts as failed when one of its spans has error status, and as not judged otherwise.
    What could not be read is said in ``notes``."""
    traces: dict[str, list] = {}
    for resource in data.get("resourceSpans", []):
        for scope in resource.get("scopeSpans", []):
            for span in scope.get("spans", []):
                span = {**span, "attrs": {a["key"]: _value(a["value"]) for a in span.get("attributes", [])}}
                traces.setdefault(span["traceId"], []).append(span)
    runs, empty, no_reply = [], 0, 0
    for trace_id, spans in traces.items():
        spans.sort(key=lambda s: int(s.get("startTimeUnixNano", 0)))
        every: dict = {}
        for span in reversed(spans):
            every |= span["attrs"]
        chats = [(s, chat) for s in spans if (chat := _chat(s["attrs"]))]
        if not chats:
            empty += 1
            continue
        failed = next((s for s in spans if s.get("status", {}).get("code") in (2, "STATUS_CODE_ERROR")), None)
        known = json.loads(every.get("faultline.run") or "{}")  # written by to_otel
        run = Run(task=chats[0][1]["messages"] and next((m["content"] for m in chats[0][1]["messages"] if m["role"] == "user"), trace_id) or trace_id,
                  id=trace_id[:12], source="imported", created=int(spans[0].get("startTimeUnixNano", 0)) / 1e9, model=chats[0][1]["model"],
                  agent=every.get("gen_ai.agent.name") or every.get("agent.name") or "",
                  status=FAILED if failed else UNJUDGED, reason=(failed or {}).get("status", {}).get("message", ""))
        for key, value in known.items():
            setattr(run, key, value)
        for n, (span, chat) in enumerate(chats):
            if not chat["replies"]:
                no_reply += 1
                continue
            step = Step(messages=chat["messages"], response=chat["replies"][0], tools=chat["tools"],
                        ms=(int(span.get("endTimeUnixNano", 0)) - int(span.get("startTimeUnixNano", 0))) // 1_000_000,
                        tokens=int(chat["out"] or 0), tokens_in=int(chat["in"] or 0))
            exact = span["attrs"].get("faultline.step")
            if exact:
                exact = json.loads(exact)
                step.messages, step.response = exact["messages"], exact["response"]
                step.results = [ToolResult(*r) for r in exact["results"]]
            else:
                answers = {m.get("tool_call_id"): m["content"] for m in (chats[n + 1][1]["messages"] if n + 1 < len(chats) else []) if m["role"] == "tool"}
                for call in step.response.get("tool_calls", []):
                    step.results.append(ToolResult(call["function"]["name"], _arguments(call["function"]["arguments"]), answers.get(call["id"], "")))
            run.steps.append(step)
        if run.steps:
            runs.append(run)
    if notes is not None:
        if empty:
            notes.append(f"{empty} of {len(traces)} traces hold no model call this can read. It reads spans with gen_ai.output.messages (OpenTelemetry) "
                         "or llm.output_messages (OpenInference); many tools leave these out unless told to record what is said")
        if no_reply:
            notes.append(f"{no_reply} model calls without a readable answer were left out")
    return runs


def _attribute(key: str, value: Any) -> dict:
    kind = {bool: "boolValue", int: "intValue", float: "doubleValue"}.get(type(value), "stringValue")
    return {"key": key, "value": {kind: str(value) if kind == "intValue" else value if kind != "stringValue" or isinstance(value, str) else json.dumps(value, ensure_ascii=False)}}


def _parts(message: dict) -> dict:
    if message.get("role") == "tool":
        return {"role": "tool", "parts": [{"type": "tool_call_response", "id": message.get("tool_call_id", ""), "response": text_of(message)}]}
    parts = [{"type": "text", "content": text_of(message)}] if text_of(message) else []
    parts += [{"type": "tool_call", "id": c.get("id", ""), "name": c["function"]["name"], "arguments": _arguments(c["function"].get("arguments"))}
              for c in message.get("tool_calls") or []]
    return {"role": message.get("role", "user"), "parts": parts}


def to_otel(runs: list[Run]) -> dict:
    """OTLP JSON: a span for each run, inside it one for each model call and each tool."""
    spans = []
    for run in runs:
        trace = hashlib.sha256(run.id.encode()).hexdigest()[:32]
        now = int(run.created * 1e9)

        def span(name: str, attrs: dict, start: int, end: int, number: int, parent: str = "", bad: str | None = None) -> str:
            own = hashlib.sha256(f"{run.id}:{number}".encode()).hexdigest()[:16]
            spans.append({"traceId": trace, "spanId": own, **({"parentSpanId": parent} if parent else {}), "name": name, "kind": 1,
                          "startTimeUnixNano": str(start), "endTimeUnixNano": str(end),
                          "attributes": [_attribute(k, v) for k, v in attrs.items() if v not in (None, "")],
                          "status": {"code": 2, "message": bad} if bad is not None else {}})
            return own

        known = {k: getattr(run, k) for k in ("id", "task", "status", "reason", "output", "created", "agent", "model", "parallel", "values", "made")}
        root = span(f"invoke_agent {run.agent}".strip(), {"gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": run.agent, "faultline.run": known},
                    now, now + sum(s.ms for s in run.steps) * 1_000_000, 0, bad=run.reason if run.status == FAILED else None)
        number = 0
        for step in run.steps:
            number += 1
            end = now + step.ms * 1_000_000
            span(f"chat {run.model}".strip(), {
                "gen_ai.operation.name": "chat", "gen_ai.request.model": run.model, "gen_ai.input.messages": [_parts(m) for m in step.messages],
                "gen_ai.output.messages": [_parts(step.response)], "gen_ai.tool.definitions": [{"type": "function", **t["function"]} for t in step.tools if "function" in t] or None,
                "gen_ai.usage.input_tokens": step.tokens_in, "gen_ai.usage.output_tokens": step.tokens, "faultline.tools": step.tools or None,
                "faultline.step": {"messages": step.messages, "response": step.response, "results": [[r.name, r.args, r.result, r.error] for r in step.results]}},
                now, end, number, root)
            now = end
            for result in step.results:
                number += 1
                span(f"execute_tool {result.name}", {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": result.name,
                     "gen_ai.tool.call.arguments": result.args, "gen_ai.tool.call.result": result.result}, now, now, number, root,
                     bad=result.result if result.error else None)
    return {"resourceSpans": [{"resource": {"attributes": [_attribute("service.name", "faultline")]},
                               "scopeSpans": [{"scope": {"name": "faultline", "version": VERSION}, "spans": spans}]}]}


def load(text: str, notes: list[str] | None = None) -> list[Run]:
    """Work out the format of a file and read it. JSON and JSON Lines both work."""
    try:
        items = json.loads(text)
        items = items if isinstance(items, list) else [items]
    except ValueError:
        items = [json.loads(line) for line in text.splitlines() if line.strip()]
    if items and isinstance(items[0], dict) and "role" in items[0]:
        items = [{"messages": items}]
    runs = []
    for item in items:
        if "resourceSpans" in item:
            runs += from_otel(item, notes)
        elif "messages" in item:
            runs.append(from_messages(item["messages"], item.get("passed"), item.get("reason", ""),
                                      item.get("task"), item.get("tools")))
        elif "steps" in item:
            runs.append(Run.from_dict(item))
        else:
            raise ValueError("expected 'messages', 'steps' or 'resourceSpans'")
    return runs
