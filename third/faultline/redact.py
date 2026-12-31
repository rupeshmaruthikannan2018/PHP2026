"""Take personal data and secrets out of runs before they are shown to anyone else.

What looks like an address, a number or a key is replaced by a stand-in such as
``[email 1]``. The same text always gets the same stand-in, so a reader still
sees that two steps speak of the same thing. Names of people cannot be told
from other words, so they stay unless a pattern for them is given.
"""
from __future__ import annotations

import re
from typing import Any

from .trace import Run

SECRET_NAME = r"(?:pass(?:word|wd|phrase)?|secret|token|api[_-]?key|access[_-]?key|private[_-]?key|authorization|credential)s?"
KINDS = [
    ("key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S)),
    ("key", re.compile(r"\beyJ[\w-]{8,}\.[\w-]{8,}\.[\w-]{8,}")),
    ("key", re.compile(r"(?i)(?<=\bbearer )[\w.~+/=-]{8,}")),
    ("key", re.compile(r"(?i)(?<=://)[^\s/@:]+:[^\s/@]+(?=@)")),
    ("key", re.compile(rf"(?i)(?<![a-z]){SECRET_NAME}[\"']?\s*[:=]\s*[\"']?(?P<it>[^\s\"',;}}]{{4,}})")),
    ("email", re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")),
    ("card", re.compile(r"(?<![\w.-])\d(?:[ -]?\d){12,18}(?![\w-])")),
    ("phone", re.compile(r"(?<![\w.-])(?:\+\d{1,3}[ -]?)(?:\(?\d{2,5}\)?[ -]?){2,4}\d{2,4}(?![\w-])")),
    ("address", re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")),
]
LONG = re.compile(r"(?<![\w/+-])[\w-]{20,}(?![\w/+-])")


def _is_card(text: str) -> bool:
    digits = [int(c) for c in text if c.isdigit()]
    return sum(d if i % 2 == 0 else d * 2 - 9 * (d > 4) for i, d in enumerate(reversed(digits))) % 10 == 0


def _is_key(text: str) -> bool:
    """A long word that nobody would write: letters in both cases, or a prefix, mixed with digits."""
    digits = sum(c.isdigit() for c in text)
    return digits >= 3 and any(c.islower() for c in text) and (any(c.isupper() for c in text) or re.match(r"[a-z]{2,8}[-_]", text) is not None)


class Redactor:
    def __init__(self, patterns: list[str] | tuple[str, ...] = ()):
        self.kinds = [*(("hidden", re.compile(p)) for p in patterns), *KINDS]
        self.known: dict[str, str] = {}
        self._counts: dict[str, int] = {}

    def _name(self, kind: str, found: str) -> str:
        if found not in self.known:
            self._counts[kind] = self._counts.get(kind, 0) + 1
            self.known[found] = f"[{kind} {self._counts[kind]}]"
        return self.known[found]

    def text(self, value: str) -> str:
        for kind, pattern in self.kinds:
            def put(m: re.Match, kind=kind) -> str:
                found = m["it"] if "it" in m.re.groupindex else m[0]
                if kind == "card" and not _is_card(found) or found.startswith("[") and found.rstrip("]") != found:
                    return m[0]
                return m[0].replace(found, self._name(kind, found))

            value = pattern.sub(put, value)
        return LONG.sub(lambda m: self._name("key", m[0]) if _is_key(m[0]) else m[0], value)

    def value(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {k: self._name("key", v) if isinstance(v, str) and v and re.fullmatch(rf"(?i)\w*{SECRET_NAME}", str(k)) else self.value(v)
                    for k, v in value.items()}
        return [self.value(v) for v in value] if isinstance(value, (list, tuple)) else value

    def run(self, run: Run) -> Run:
        """A copy without what was found. It is for reading: it can no longer be replayed faithfully."""
        data = run.to_dict()
        kept = {k: data[k] for k in ("id", "created", "agent", "model", "status", "source", "parallel")}
        steps = []
        for step in data["steps"]:
            tools = step.pop("tools")  # written by the maker of the agent, and needed to understand it
            steps.append({**self.value(step), "tools": self.value(tools)})
        return Run.from_dict({**self.value({k: v for k, v in data.items() if k != "steps"}), **kept, "steps": steps})
