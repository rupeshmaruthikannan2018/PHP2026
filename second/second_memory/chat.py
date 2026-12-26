"""Store a conversation and label every part by where it came from, so the app does not have to.

The largest weakness of trust labels is a wrong label: text copied from an email and saved as the
owner's own words is trusted. Roles come from the chat format, and pasted parts of a user message are
stored as outside text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .forgetting import forget_intent
from .memory import MAX_TEXT, Memory, WriteResult
from .text import normalise, sentences
from .trust import Origin

_FENCE = re.compile(r"```.*?(?:```|\Z)|"
                    r"<(document|email|pasted[\w-]*|page|quote|file|attachment|webpage|article)\b[^>]*>.*?(?:</\1>|\Z)|"
                    r"\"\"\".*?(?:\"\"\"|\Z)", re.S | re.I)
_REST = re.compile(r"^(?:-{2,} ?(?:forwarded|original) message.*|begin forwarded message:.*|"
                   r"from: ?.+\n(?:.*\n){0,4}?(?:to|sent|date|subject): .*|"
                   r"on .{5,80} wrote:\s*)$", re.I | re.M)
_LEAD = re.compile(r"\b(?:here(?:'s| is| are)|this is|below is|see|got|received|pasted?|copied|says?|said|wrote|reads?|"
                   r"summari[sz]e|translate|check|read|look at|explain|review)\b[^\n]{0,80}:[ \t]*\n+(?=\S)", re.I)
_QUOTE_LINE = re.compile(r"(?:^>.*(?:\n|\Z))+", re.M)
_QUOTED = re.compile(r"[\"\u201c][^\"\u201c\u201d]{60,}[\"\u201d]")


@dataclass
class Observed:
    stored: list[WriteResult] = field(default_factory=list)
    forget_requests: list[str] = field(default_factory=list)  # not stored; pass them to forgetting.plan
    maybe_forget: list[str] = field(default_factory=list)  # stored; worth asking the owner about


def split_pasted(text: str) -> tuple[str, list[str]]:
    """Part a message into what the person typed and what they pasted in."""
    pasted: list[str] = []

    def take(m: re.Match[str]) -> str:
        pasted.append(m[0])
        return "\n"

    own = text
    for pattern in (_FENCE, _QUOTE_LINE, _QUOTED):
        own = pattern.sub(take, own)
    for pattern in (_REST, _LEAD):
        m = pattern.search(own)
        if m:
            start = m.start() if pattern is _REST else m.end()
            pasted.append(own[start:])
            own = own[:start]
    return own.strip(), [p.strip() for p in pasted if p.strip()]


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [p.get("text") if isinstance(p, dict) else p for p in content]
        return "\n".join(p for p in parts if isinstance(p, str))
    if content is None:
        return ""
    raise ValueError("a message needs text content")


def _results(message: dict[str, Any]) -> list[tuple[str, str]]:
    """Tool results that some chat formats put inside a user message."""
    content = message.get("content")
    if not isinstance(content, list):
        return []
    return [(str(p.get("tool_use_id", "")), _text(p.get("content"))) for p in content
            if isinstance(p, dict) and p.get("type") == "tool_result"]


def _tool_names(messages: list[dict[str, Any]]) -> dict[str, str]:
    names: dict[str, str] = {}
    for m in messages:
        for call in m.get("tool_calls") or []:
            if isinstance(call, dict) and isinstance(call.get("function"), dict):
                names[str(call.get("id"))] = str(call["function"].get("name", "tool"))
        if isinstance(m.get("content"), list):
            for p in m["content"]:
                if isinstance(p, dict) and p.get("type") == "tool_use":
                    names[str(p.get("id"))] = str(p.get("name", "tool"))
    return names


def _echo(sentence: str, outside: list[str]) -> bool:
    s = " ".join(normalise(sentence).casefold().split()).strip(" .")
    return len(s.split()) >= 6 and any(s in o for o in outside)


def observe(memory: Memory, space: str, messages: list[dict[str, Any]], *, session: str, at: Any = None) -> Observed:
    """Store new messages of a chat in OpenAI or Anthropic format. System messages are left out.

    Pass each message once, as it arrives. A request to forget something is reported, not stored,
    because it often repeats the private detail.
    """
    if not session:
        raise ValueError("a session name is needed")
    if not isinstance(messages, list) or not all(isinstance(m, dict) for m in messages):
        raise ValueError("messages must be a list of objects")
    out = Observed()
    names = _tool_names(messages)
    # What outside text this session has already seen, to notice the user message that repeats it.
    outside = [" ".join(normalise(i.text).casefold().split()) for i in memory.items(space, session=session, limit=500)
               if memory.policy.untrusted(i.trust)]

    def store(text: str, origin: Origin, source: str = "") -> None:
        for start in range(0, len(text), MAX_TEXT):
            part = text[start : start + MAX_TEXT]
            if part.strip():
                out.stored.append(memory.remember(space, part, origin=origin, kind="episode", source=source, session=session,
                                                  at=at))
                if origin not in (Origin.USER, Origin.AGENT):
                    outside.append(" ".join(normalise(part).casefold().split()))

    for m in messages:
        role = m.get("role")
        if role in ("system", "developer"):
            continue
        if role in ("tool", "function"):
            name = m.get("name") or names.get(str(m.get("tool_call_id")), "tool")
            store(_text(m.get("content")), Origin.TOOL, f"tool:{name}")
        elif role == "assistant":
            store(_text(m.get("content")), Origin.AGENT)
        elif role == "user":
            for call_id, text in _results(m):
                store(text, Origin.TOOL, "tool:" + names.get(call_id, "tool"))
            own, pasted = split_pasted(_text(m.get("content")))
            for text in pasted:
                store(text, Origin.DOCUMENT, "pasted by the owner")
            copied = [s for s in sentences(own) if _echo(s, outside)]
            for s in copied:
                own = own.replace(s, " ")
                store(s, Origin.DOCUMENT, "repeated from outside text")
            asks = forget_intent(memory, own)
            if asks == "yes":
                out.forget_requests.append(own)
            else:
                store(own, Origin.USER)
                if asks == "maybe":
                    out.maybe_forget.append(own)
        else:
            raise ValueError("a message role must be system, user, assistant or tool")
    return out
