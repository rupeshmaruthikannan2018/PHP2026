"""Read runs recorded by other tools.

Two inputs are understood: a plain OpenAI-style conversation, and OTLP JSON
spans that follow the OpenTelemetry GenAI conventions.
"""
from __future__ import annotations

import json
from typing import Any

from .trace import FAILED, PASSED, UNJUDGED, Run, Step, ToolResult, _arguments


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


def from_otel(data: dict) -> list[Run]:
    """One run per trace. OpenTelemetry does not say whether the task succeeded,
    so a trace counts as failed when one of its spans has error status, and as not judged otherwise."""
    traces: dict[str, list] = {}
    for resource in data.get("resourceSpans", []):
        for scope in resource.get("scopeSpans", []):
            for span in scope.get("spans", []):
                span = {**span, "attrs": {a["key"]: _value(a["value"]) for a in span.get("attributes", [])}}
                traces.setdefault(span["traceId"], []).append(span)
    runs = []
    for trace_id, spans in traces.items():
        spans.sort(key=lambda s: int(s.get("startTimeUnixNano", 0)))
        chats = [s for s in spans if s["attrs"].get("gen_ai.output.messages")]
        if not chats:
            continue
        failed = next((s for s in spans if s.get("status", {}).get("code") in (2, "STATUS_CODE_ERROR")), None)
        run = Run(task=trace_id, id=trace_id[:12], source="imported",
                  created=int(spans[0].get("startTimeUnixNano", 0)) / 1e9,
                  model=chats[0]["attrs"].get("gen_ai.request.model", ""),
                  agent=next((s["attrs"]["gen_ai.agent.name"] for s in spans if "gen_ai.agent.name" in s["attrs"]), ""),
                  status=FAILED if failed else UNJUDGED,
                  reason=(failed or {}).get("status", {}).get("message", ""))
        for n, span in enumerate(chats):
            attrs = span["attrs"]
            replies = _otel_messages(attrs["gen_ai.output.messages"])
            messages = _otel_messages(attrs.get("gen_ai.system_instructions") and [
                {"role": "system", "parts": json.loads(attrs["gen_ai.system_instructions"])
                 if isinstance(attrs["gen_ai.system_instructions"], str) else attrs["gen_ai.system_instructions"]}])
            messages += _otel_messages(attrs.get("gen_ai.input.messages"))
            if not replies:
                continue
            step = Step(messages=messages, response=replies[0],
                        ms=(int(span.get("endTimeUnixNano", 0)) - int(span.get("startTimeUnixNano", 0))) // 1_000_000,
                        tokens=attrs.get("gen_ai.usage.output_tokens") or 0, tokens_in=attrs.get("gen_ai.usage.input_tokens") or 0)
            answers = {}
            if n + 1 < len(chats):
                answers = {m["tool_call_id"]: m["content"] for m in
                           _otel_messages(chats[n + 1]["attrs"].get("gen_ai.input.messages")) if m["role"] == "tool"}
            for call in replies[0].get("tool_calls", []):
                step.results.append(ToolResult(call["function"]["name"], _arguments(call["function"]["arguments"]),
                                               answers.get(call["id"], "")))
            run.steps.append(step)
        if run.steps:
            runs.append(run)
    return runs


def load(text: str) -> list[Run]:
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
            runs += from_otel(item)
        elif "messages" in item:
            runs.append(from_messages(item["messages"], item.get("passed"), item.get("reason", ""),
                                      item.get("task"), item.get("tools")))
        elif "steps" in item:
            runs.append(Run.from_dict(item))
        else:
            raise ValueError("expected 'messages', 'steps' or 'resourceSpans'")
    return runs
