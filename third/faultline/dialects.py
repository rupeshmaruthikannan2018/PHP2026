"""The three ways programs talk to a model, translated to and from one.

Inside Faultline a conversation is a list of Chat Completions messages. Agents
also use OpenAI's newer Responses interface or Anthropic's Messages, so each
dialect here can read a request, write an answer, whole or in pieces, and read
an answer that a real service gave. ``strict`` refuses what only the original
service can do; when just listening it is left out instead.
"""
from __future__ import annotations

import json
import time
from typing import Any, Iterator

from .trace import _arguments, text_of

PASSED_ON = ("response_format", "stop", "max_tokens")  # what an agent asks for that changes the meaning of its request


class Unsupported(ValueError):
    """A request that needs something only the original service has."""


def _named(name: str, arguments: Any, call_id: str) -> dict:
    return {"id": call_id, "type": "function", "function": {
        "name": name, "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False)}}


def _object(raw: Any) -> dict:
    value = _arguments(raw)
    return value if isinstance(value, dict) else {"input": value}


def _choice(params: dict, choice: Any) -> None:
    """"auto" is what a service does anyway, and some models refuse to be told."""
    if choice not in (None, "auto"):
        params["tool_choice"] = choice


def _parts(content: Any) -> Any:
    """Content as Chat Completions writes it: plain text, or parts if there is more than text."""
    if not isinstance(content, list):
        return "" if content is None else content
    out = []
    for part in content:
        kind = part.get("type") if isinstance(part, dict) else None
        if kind is None:
            out.append({"type": "text", "text": str(part)})
        elif kind in ("text", "input_text", "output_text", "refusal"):
            out.append({"type": "text", "text": part.get("text") or part.get("refusal") or ""})
        elif kind == "input_image":
            out.append({"type": "image_url", "image_url": {"url": part.get("image_url") or part.get("file_id") or ""}})
        elif kind == "image":
            source = part.get("source") or {}
            url = source.get("url") or f"data:{source.get('media_type')};base64,{source.get('data')}"
            out.append({"type": "image_url", "image_url": {"url": url}})
        else:
            out.append(part)
    if all(p.get("type") == "text" for p in out):
        return "\n".join(p["text"] for p in out)
    return out


def _say(messages: list[dict], text: Any = "", calls: list[dict] | None = None) -> None:
    """Add what the assistant said. Text and calls that belong to one answer end up in one message."""
    last = messages[-1] if messages else {}
    if last.get("role") != "assistant" or text and (last.get("tool_calls") or last["content"]):
        last = {"role": "assistant", "content": ""}
        messages.append(last)
    last["content"] = text or last["content"]
    if calls:
        last["tool_calls"] = [*last.get("tool_calls", []), *calls]


class Chat:
    """OpenAI Chat Completions, which most other services copy."""

    path = "/chat/completions"

    @staticmethod
    def read(body: dict, before: list[dict] | None = None, strict: bool = True) -> tuple[list[dict], list[dict], dict]:
        messages = []
        for message in body.get("messages") or []:
            message = {k: v for k, v in message.items() if v is not None}
            if message.get("role") == "developer":
                message["role"] = "system"
            messages.append({**message, "content": message.get("content", "")})
        params = {k: body[k] for k in PASSED_ON if body.get(k) is not None}
        if body.get("max_completion_tokens"):
            params["max_tokens"] = body["max_completion_tokens"]
        _choice(params, body.get("tool_choice"))
        return messages, list(body.get("tools") or []), params

    @staticmethod
    def write(reply: dict, body: dict, number: int, used: tuple[int, int]) -> dict:
        calls = reply.get("tool_calls")
        message = {"role": "assistant", "content": reply.get("content") or (None if calls else ""), **({"tool_calls": calls} if calls else {})}
        return {"id": f"chatcmpl-{number}", "object": "chat.completion", "created": int(time.time()), "model": body.get("model") or "model",
                "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if calls else "stop", "logprobs": None}],
                "usage": {"prompt_tokens": used[0], "completion_tokens": used[1], "total_tokens": sum(used)}}

    @staticmethod
    def pieces(answer: dict, body: dict) -> Iterator[tuple[str | None, Any]]:
        choice = answer["choices"][0]
        message = choice["message"]
        head = {k: answer[k] for k in ("id", "created", "model")} | {"object": "chat.completion.chunk"}
        delta: dict = {"role": "assistant", "content": message["content"]}
        if message.get("tool_calls"):
            delta["tool_calls"] = [{"index": i, **c} for i, c in enumerate(message["tool_calls"])]
        yield None, {**head, "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
        yield None, {**head, "choices": [{"index": 0, "delta": {}, "finish_reason": choice["finish_reason"]}]}
        if (body.get("stream_options") or {}).get("include_usage"):
            yield None, {**head, "choices": [], "usage": answer["usage"]}
        yield None, "[DONE]"

    @staticmethod
    def heard(answer: dict) -> tuple[dict, int, int]:
        """The message in a service's answer, with the tokens read and written."""
        used = answer.get("usage") or {}
        return answer["choices"][0]["message"], used.get("prompt_tokens") or 0, used.get("completion_tokens") or 0

    @staticmethod
    def joined(events: list[dict]) -> dict:
        """A whole answer from the pieces it arrived in."""
        text, calls, used, model = [], {}, {}, ""
        for data in events:
            used, model = data.get("usage") or used, data.get("model") or model
            for choice in (data.get("choices") or [])[:1]:
                delta = choice.get("delta") or {}
                text.append(delta.get("content") or "")
                for part in delta.get("tool_calls") or []:
                    call = calls.setdefault(part.get("index", 0), {"id": "", "function": {"name": "", "arguments": ""}})
                    call["id"] = part.get("id") or call["id"]
                    for key in ("name", "arguments"):
                        call["function"][key] += (part.get("function") or {}).get(key) or ""
        return {"model": model, "usage": used,
                "choices": [{"message": {"content": "".join(text), "tool_calls": [calls[i] for i in sorted(calls)]}}]}


class Responses:
    """OpenAI's Responses interface, which its own agent library uses."""

    path = "/responses"

    @staticmethod
    def read(body: dict, before: list[dict] | None = None, strict: bool = True) -> tuple[list[dict], list[dict], dict]:
        if strict and (body.get("conversation") or body.get("prompt")):
            raise Unsupported("conversations and prompts kept at OpenAI are not available here; send the messages themselves")
        # Instructions belong to one request only, so those of the request before are not repeated.
        messages = [{"role": "system", "content": body["instructions"]}] if body.get("instructions") else []
        messages += before or []
        items = body.get("input") or []
        for item in [{"role": "user", "content": items}] if isinstance(items, str) else items:
            kind = item.get("type") or "message"
            if kind == "message":
                role = {"developer": "system"}.get(item["role"], item["role"])
                content = _parts(item.get("content"))
                if role == "assistant":
                    _say(messages, content)
                else:
                    messages.append({"role": role, "content": content})
            elif kind == "function_call":
                _say(messages, calls=[_named(item["name"], item.get("arguments") or "{}", item["call_id"])])
            elif kind == "custom_tool_call":
                _say(messages, calls=[_named(item["name"], {"input": item.get("input") or ""}, item["call_id"])])
            elif kind in ("function_call_output", "custom_tool_call_output"):
                messages.append({"role": "tool", "tool_call_id": item["call_id"], "content": _parts(item.get("output"))})
            elif kind != "reasoning":  # what a model thought is not given to another one
                if strict:
                    raise Unsupported(f"{kind!r} only works at OpenAI itself")
                _say(messages, f"[{kind}]")
        tools = []
        for tool in body.get("tools") or []:
            if tool.get("type") == "function":
                tools.append({"type": "function", "function": {k: tool[k] for k in ("name", "description", "parameters", "strict") if tool.get(k) is not None}})
            elif tool.get("type") == "custom":
                tools.append({"type": "function", "function": {"name": tool["name"], "description": tool.get("description") or "", "parameters": {
                    "type": "object", "properties": {"input": {"type": "string"}}, "required": ["input"]}}})
            elif strict:
                raise Unsupported(f"the tool {tool.get('type')!r} runs at OpenAI, so it cannot be repeated here")
        params: dict = {}
        if body.get("max_output_tokens"):
            params["max_tokens"] = body["max_output_tokens"]
        wanted = (body.get("text") or {}).get("format") or {}
        if wanted.get("type") == "json_schema":
            params["response_format"] = {"type": "json_schema", "json_schema": {k: v for k, v in wanted.items() if k != "type"}}
        elif wanted.get("type") == "json_object":
            params["response_format"] = wanted
        choice = body.get("tool_choice")
        _choice(params, {"type": "function", "function": {"name": choice["name"]}} if isinstance(choice, dict) and choice.get("name") else choice)
        return messages, tools, params

    @staticmethod
    def write(reply: dict, body: dict, number: int, used: tuple[int, int]) -> dict:
        custom = {t["name"] for t in body.get("tools") or [] if t.get("type") == "custom"}
        output: list[dict] = []
        if reply.get("content") or not reply.get("tool_calls"):
            output.append({"id": f"msg_{number}", "type": "message", "role": "assistant", "status": "completed",
                           "content": [{"type": "output_text", "text": reply.get("content") or "", "annotations": [], "logprobs": []}]})
        for i, call in enumerate(reply.get("tool_calls") or []):
            name, arguments = call["function"]["name"], call["function"]["arguments"]
            if name in custom:
                output.append({"id": f"ctc_{number}_{i}", "type": "custom_tool_call", "call_id": call["id"], "name": name,
                               "input": str(_object(arguments).get("input", ""))})
            else:
                output.append({"id": f"fc_{number}_{i}", "type": "function_call", "status": "completed", "call_id": call["id"],
                               "name": name, "arguments": arguments})
        return {"id": f"resp_{number}", "object": "response", "created_at": int(time.time()), "status": "completed", "error": None,
                "incomplete_details": None, "instructions": body.get("instructions"), "metadata": body.get("metadata") or {},
                "model": body.get("model") or "model", "output": output, "parallel_tool_calls": body.get("parallel_tool_calls") is not False,
                "previous_response_id": body.get("previous_response_id"), "temperature": body.get("temperature"), "top_p": body.get("top_p"),
                "tool_choice": body.get("tool_choice") or "auto", "tools": body.get("tools") or [], "text": body.get("text") or {"format": {"type": "text"}},
                "usage": {"input_tokens": used[0], "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0}, "output_tokens": used[1],
                          "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": sum(used)}}

    @staticmethod
    def pieces(answer: dict, body: dict) -> Iterator[tuple[str | None, Any]]:
        events: list[tuple[str, dict]] = []
        begun = {**answer, "status": "in_progress", "output": [], "usage": None}
        events += [("response.created", {"response": begun}), ("response.in_progress", {"response": begun})]
        for i, item in enumerate(answer["output"]):
            at = {"item_id": item["id"], "output_index": i}
            if item["type"] == "message":
                part = item["content"][0]
                inside = {**at, "content_index": 0}
                events += [("response.output_item.added", {"output_index": i, "item": {**item, "status": "in_progress", "content": []}}),
                           ("response.content_part.added", {**inside, "part": {**part, "text": ""}}),
                           ("response.output_text.delta", {**inside, "delta": part["text"], "logprobs": []}),
                           ("response.output_text.done", {**inside, "text": part["text"], "logprobs": []}),
                           ("response.content_part.done", {**inside, "part": part})]
            else:
                key, name = ("input", "custom_tool_call_input") if item["type"] == "custom_tool_call" else ("arguments", "function_call_arguments")
                done = {key: item[key], **({"name": item["name"]} if key == "arguments" else {})}
                events += [("response.output_item.added", {"output_index": i, "item": {**item, key: ""}}),
                           (f"response.{name}.delta", {**at, "delta": item[key]}), (f"response.{name}.done", {**at, **done})]
            events.append(("response.output_item.done", {"output_index": i, "item": item}))
        events.append(("response.completed", {"response": answer}))
        for number, (kind, data) in enumerate(events):
            yield kind, {"type": kind, "sequence_number": number, **data}

    @staticmethod
    def heard(answer: dict) -> tuple[dict, int, int]:
        used, messages = answer.get("usage") or {}, []
        for item in answer.get("output") or []:
            if item["type"] == "message":
                _say(messages, _parts(item["content"]))
            elif item["type"] == "function_call":
                _say(messages, calls=[_named(item["name"], item.get("arguments") or "{}", item["call_id"])])
            elif item["type"] == "custom_tool_call":
                _say(messages, calls=[_named(item["name"], {"input": item.get("input") or ""}, item["call_id"])])
            elif item["type"] != "reasoning":  # a search or program run by the service: worth seeing, though not the agent's own tool
                _say(messages, f"[{item['type']}]")
        said = "\n".join(text_of(m) for m in messages if text_of(m))
        calls = [c for m in messages for c in m.get("tool_calls") or []]
        return {"content": said, "tool_calls": calls}, used.get("input_tokens") or 0, used.get("output_tokens") or 0

    @staticmethod
    def joined(events: list[dict]) -> dict:
        return next(e["response"] for e in reversed(events) if e.get("type") in ("response.completed", "response.incomplete"))


class Messages:
    """Anthropic's Messages."""

    path = "/messages"

    @staticmethod
    def read(body: dict, before: list[dict] | None = None, strict: bool = True) -> tuple[list[dict], list[dict], dict]:
        messages = [{"role": "system", "content": _parts(body["system"])}] if body.get("system") else []
        for message in body.get("messages") or []:
            content = message["content"]
            if isinstance(content, str):
                messages.append({"role": message["role"], "content": content})
                continue
            if message["role"] == "assistant":
                calls = [_named(b["name"], b.get("input") or {}, b["id"]) for b in content if b["type"] == "tool_use"]
                said = {"role": "assistant", "content": _parts([b for b in content if b["type"] == "text"])}
                messages.append({**said, **({"tool_calls": calls} if calls else {})})
                continue
            for block in content:
                if block["type"] == "tool_result":
                    messages.append({"role": "tool", "tool_call_id": block["tool_use_id"], "content": _parts(block.get("content"))})
            if rest := [b for b in content if b["type"] != "tool_result"]:
                messages.append({"role": message["role"], "content": _parts(rest)})
        tools = []
        for tool in body.get("tools") or []:
            if "input_schema" not in tool:
                if not strict:
                    continue
                raise Unsupported(f"the tool {tool.get('type')!r} is built into Anthropic's models, so it cannot be repeated with another one here")
            tools.append({"type": "function", "function": {"name": tool["name"], "description": tool.get("description") or "", "parameters": tool["input_schema"]}})
        params = {k: v for k, v in (("max_tokens", body.get("max_tokens")), ("stop", body.get("stop_sequences"))) if v}
        choice = body.get("tool_choice") or {}
        _choice(params, {"type": "function", "function": {"name": choice.get("name")}} if choice.get("type") == "tool" else
                {"any": "required", "none": "none"}.get(choice.get("type")))
        return messages, tools, params

    @staticmethod
    def write(reply: dict, body: dict, number: int, used: tuple[int, int]) -> dict:
        calls = reply.get("tool_calls") or []
        content: list[dict] = [{"type": "text", "text": reply["content"], "citations": None}] if reply.get("content") else []
        content += [{"type": "tool_use", "id": c["id"], "name": c["function"]["name"], "input": _object(c["function"]["arguments"])} for c in calls]
        return {"id": f"msg_{number}", "type": "message", "role": "assistant", "model": body.get("model") or "model", "content": content,
                "stop_reason": "tool_use" if calls else "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": used[0], "output_tokens": used[1], "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}}

    @staticmethod
    def pieces(answer: dict, body: dict) -> Iterator[tuple[str | None, Any]]:
        yield "message_start", {"type": "message_start", "message": {**answer, "content": [], "stop_reason": None}}
        for i, block in enumerate(answer["content"]):
            text = block["type"] == "text"
            yield "content_block_start", {"type": "content_block_start", "index": i, "content_block": {**block, **({"text": ""} if text else {"input": {}})}}
            yield "content_block_delta", {"type": "content_block_delta", "index": i, "delta": {"type": "text_delta", "text": block["text"]} if text else {
                "type": "input_json_delta", "partial_json": json.dumps(block["input"], ensure_ascii=False)}}
            yield "content_block_stop", {"type": "content_block_stop", "index": i}
        yield "message_delta", {"type": "message_delta", "delta": {"stop_reason": answer["stop_reason"], "stop_sequence": None},
                                "usage": {"output_tokens": answer["usage"]["output_tokens"]}}
        yield "message_stop", {"type": "message_stop"}

    @staticmethod
    def heard(answer: dict) -> tuple[dict, int, int]:
        blocks, used = answer.get("content") or [], answer.get("usage") or {}
        said = "\n".join(b["text"] for b in blocks if b["type"] == "text")
        calls = [_named(b["name"], b.get("input") or {}, b["id"]) for b in blocks if b["type"] == "tool_use"]
        read = sum(used.get(k) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        return {"content": said, "tool_calls": calls}, read, used.get("output_tokens") or 0

    @staticmethod
    def joined(events: list[dict]) -> dict:
        answer: dict = {}
        written: dict[int, str] = {}
        for data in events:
            kind = data.get("type")
            if kind == "message_start":
                answer = {**data["message"], "content": []}
            elif kind == "content_block_start":
                answer["content"].append(dict(data["content_block"]))
            elif kind == "content_block_delta":
                block, delta = answer["content"][data["index"]], data["delta"]
                if delta["type"] == "text_delta":
                    block["text"] += delta["text"]
                elif delta["type"] == "input_json_delta":
                    written[data["index"]] = written.get(data["index"], "") + delta["partial_json"]
            elif kind == "message_delta":
                answer["usage"] = {**answer.get("usage", {}), **{k: v for k, v in (data.get("usage") or {}).items() if v is not None}}
        for index, text in written.items():
            answer["content"][index]["input"] = _object(text)
        return answer


ALL = (Chat, Responses, Messages)


def spoken_at(path: str):
    """The dialect used at an address, or None if it is something else."""
    return next((d for d in ALL if path.split("?")[0].rstrip("/").endswith(d.path)), None)


def error(dialect, message: str, kind: str = "invalid_request_error") -> dict:
    said = {"type": kind, "message": message}
    return {"type": "error", "error": said} if dialect is Messages else {"error": {**said, "code": None, "param": None}}


def stream_events(raw: list[bytes]) -> list[dict]:
    out = []
    for line in raw:
        if line.startswith(b"data:") and line[5:].strip() not in (b"[DONE]", b""):
            try:
                out.append(json.loads(line[5:]))
            except ValueError:
                pass
    return out
