"""What a recorded run looks like.

A run is a list of steps. One step is one model call (a decision) plus the tool
calls the agent made because of it.
"""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

VERSION = "0.2.0"
PASSED, FAILED, ERROR = "passed", "failed", "error"
UNJUDGED = "unjudged"  # captured from outside, and nobody has said yet whether it went well


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def mark(value: Any) -> str:
    """A short text that is the same for the same value, and different as soon as anything in it changes."""
    return hashlib.sha256((value if isinstance(value, str) else canonical(value)).encode(errors="replace")).hexdigest()[:16]


def _arguments(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw or "{}")
        except ValueError:
            return raw
    return raw


def text_of(message: dict) -> str:
    """What a message says. Content may be missing, or a list of parts with pictures among the text."""
    content = message.get("content")
    if isinstance(content, list):
        return "\n".join(p.get("text") or f"[{p.get('type', 'part')}]" if isinstance(p, dict) else str(p) for p in content)
    return "" if content is None else str(content)


def tool_calls(message: dict) -> list[tuple[str, Any]]:
    """The (name, arguments) pairs in an OpenAI-style assistant message."""
    return [
        (c["function"]["name"], _arguments(c["function"].get("arguments")))
        for c in message.get("tool_calls") or []
    ]


def action_key(message: dict) -> str:
    """Identifies what a decision *does*.

    Two replies that call the same tools with the same arguments are the same
    decision, whatever call ids or chatter surround them. Without tool calls
    the text itself is the decision.
    """
    calls = tool_calls(message)
    return canonical(calls) if calls else canonical(text_of(message).strip())


def describe(message: dict) -> str:
    calls = tool_calls(message)
    if calls:
        return "; ".join(
            f"{name}({', '.join(f'{k}={v!r}' for k, v in args.items()) if isinstance(args, dict) else args})"
            for name, args in calls
        )
    return text_of(message).strip() or "(empty reply)"


@dataclass
class ToolResult:
    name: str
    args: Any
    result: str
    error: bool = False


@dataclass
class Step:
    messages: list[dict]
    response: dict
    tools: list[dict] = field(default_factory=list)
    results: list[ToolResult] = field(default_factory=list)
    ms: int = 0
    tokens: int = 0      # written by the model
    tokens_in: int = 0   # read by it
    replayed: bool = False


@dataclass
class Run:
    task: Any
    steps: list[Step] = field(default_factory=list)
    status: str = ERROR
    reason: str = ""
    output: Any = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created: float = field(default_factory=time.time)
    agent: str = ""
    model: str = ""
    source: str = "recorded"
    parallel: bool = False  # model calls overlapped, so their order can change from run to run
    values: list = field(default_factory=list)  # [step, name, value] of each ctx.value(...)
    made: dict = field(default_factory=dict)  # what produced it: seed, versions, settings, and marks of the code and files

    @property
    def passed(self) -> bool:
        return self.status == PASSED

    @property
    def seconds(self) -> float:
        """Time spent waiting for the model."""
        return sum(s.ms for s in self.steps) / 1000

    def cost(self, price: tuple | list) -> float:
        """``price`` is what a million tokens cost to read and to write."""
        return sum(s.tokens_in * price[0] + s.tokens * price[1] for s in self.steps) / 1e6

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Run":
        data = dict(data)
        data["steps"] = [
            Step(**{**s, "results": [ToolResult(**r) for r in s.get("results", [])]})
            for s in data.get("steps", [])
        ]
        return cls(**data)
