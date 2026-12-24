"""What a recorded run looks like.

A run is a list of steps. One step is one model call (a decision) plus the tool
calls the agent made because of it.
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

PASSED, FAILED, ERROR = "passed", "failed", "error"


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _arguments(raw: Any) -> Any:
    if isinstance(raw, str):
        try:
            return json.loads(raw or "{}")
        except ValueError:
            return raw
    return raw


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
    return canonical(calls) if calls else canonical((message.get("content") or "").strip())


def describe(message: dict) -> str:
    calls = tool_calls(message)
    if calls:
        return "; ".join(
            f"{name}({', '.join(f'{k}={v!r}' for k, v in args.items()) if isinstance(args, dict) else args})"
            for name, args in calls
        )
    return (message.get("content") or "").strip() or "(empty reply)"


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
    tokens: int = 0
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

    @property
    def passed(self) -> bool:
        return self.status == PASSED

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
