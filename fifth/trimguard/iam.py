"""IAM policy language: wildcards, normal form, and an evaluator."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache

from . import catalog


@lru_cache(65536)
def _regex(pattern: str, fold: bool) -> re.Pattern:
    body = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.compile(body, re.S | (re.I if fold else 0))


def _open_variables(pattern: str) -> str:
    """Policy variables such as ${aws:username} can become anything."""
    return re.sub(r"\$\{[^}]*\}", "*", pattern)


def match_action(pattern: str, action: str) -> bool:
    return _regex(pattern, True).fullmatch(action) is not None


def match_resource(pattern: str, arn: str) -> bool:
    return _regex(_open_variables(pattern), False).fullmatch(arn) is not None


def touches(pattern: str, arn: str) -> bool:
    """Could `pattern` cover the resource seen in a log?

    Some logged resources are only partly known (a secret's random suffix, a missing account
    id) and carry wildcards themselves, so the comparison runs in both directions.
    """
    if match_resource(pattern, arn):
        return True
    return arn != "*" and ("*" in arn or "?" in arn) and match_resource(arn, pattern)


@lru_cache(65536)
def covers(outer: str, inner: str, fold: bool = False) -> bool:
    """True only if every string matching `inner` also matches `outer`.

    Walks `inner` as an automaton over the set of positions reachable in `outer`.
    A policy variable in `inner` is read as "*", so the answer errs towards False.
    A variable in `outer` is matched only by the same literal text.
    """
    if outer == inner or outer == "*":
        return True
    if "${" in outer:
        return False
    inner = _open_variables(inner)
    if fold:
        outer, inner = outer.lower(), inner.lower()
    n = len(outer)

    def close(states):
        out = set(states)
        for s in sorted(states):
            while s < n and outer[s] == "*":
                s += 1
                out.add(s)
        return frozenset(out)

    def step(states, char):
        nxt = set()
        for s in states:
            if s < n:
                if outer[s] == "*":
                    nxt.add(s)
                elif outer[s] == "?" or outer[s] == char:
                    nxt.add(s + 1)
        return close(nxt)

    alphabet = set(outer) - {"*", "?"} | {"\x00"}  # \x00 stands for "any other character"
    seen, todo = set(), [(0, close({0}))]
    while todo:
        i, states = todo.pop()
        if (i, states) in seen:
            continue
        seen.add((i, states))
        if i == len(inner):
            if n not in states:
                return False
            continue
        char = inner[i]
        if char == "*":
            todo.append((i + 1, states))
            todo.extend((i, step(states, a)) for a in alphabet)
        elif char == "?":
            todo.extend((i + 1, step(states, a)) for a in alphabet)
        else:
            todo.append((i + 1, step(states, char)))
    return True


def as_list(value) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


@dataclass(frozen=True)
class Statement:
    effect: str
    actions: tuple = ()
    not_actions: tuple = ()
    resources: tuple = ()
    not_resources: tuple = ()
    condition: str = ""  # canonical JSON, "" when there is none
    sid: str = ""

    def matches_action(self, action: str) -> bool:
        if self.not_actions:
            return not any(match_action(p, action) for p in self.not_actions)
        return any(match_action(p, action) for p in self.actions)

    def matches_resource(self, arn: str | None) -> bool:
        """`arn` None means "the log did not say which resource": assume it could match."""
        if arn is None:
            return True
        if self.not_resources:
            return not any(match_resource(p, arn) for p in self.not_resources)
        return any(touches(p, arn) for p in self.resources)

    def matches(self, action: str, arn: str | None) -> bool:
        return self.matches_action(action) and self.matches_resource(arn)

    def to_json(self) -> dict:
        out: dict = {"Sid": self.sid} if self.sid else {}
        out["Effect"] = self.effect
        for key, vals in (("Action", self.actions), ("NotAction", self.not_actions),
                          ("Resource", self.resources), ("NotResource", self.not_resources)):
            if vals:
                out[key] = list(vals)
        if self.condition:
            out["Condition"] = json.loads(self.condition)
        return out


def canonical_condition(cond) -> str:
    if not cond:
        return ""
    norm = {op: {k: sorted(str(x) if not isinstance(x, bool) else str(x).lower() for x in as_list(v))
                 for k, v in kv.items()} for op, kv in cond.items()}
    return json.dumps(norm, sort_keys=True)


def parse_statement(raw: dict) -> Statement:
    return Statement(
        effect=raw.get("Effect", "Allow"),
        actions=tuple(as_list(raw.get("Action"))),
        not_actions=tuple(as_list(raw.get("NotAction"))),
        resources=tuple(as_list(raw.get("Resource"))),
        not_resources=tuple(as_list(raw.get("NotResource"))),
        condition=canonical_condition(raw.get("Condition")),
        sid=raw.get("Sid") or "",
    )


def parse_policy(doc) -> list[Statement]:
    if isinstance(doc, str):
        doc = json.loads(doc)
    return [parse_statement(s) for s in as_list(doc.get("Statement"))]


@lru_cache(4096)
def expand(statement: Statement) -> tuple[str, ...]:
    """Every real AWS action the statement names."""
    if statement.not_actions:
        return tuple(a for a in catalog.all_actions() if statement.matches_action(a))
    out = set()
    for pattern in statement.actions:
        if "*" not in pattern and "?" not in pattern:
            out.add(catalog.canonical(pattern) or pattern)
        else:
            rx = _regex(pattern, True)
            out.update(a for a in catalog.all_actions() if rx.fullmatch(a))
    return tuple(sorted(out))


def allows(statements, action: str, arn: str | None) -> bool:
    """Could this be allowed? Conditions are assumed to hold on Allow and to fail on Deny."""
    ok = False
    for s in statements:
        if s.matches(action, arn):
            if s.effect == "Deny":
                if not s.condition and arn is not None:
                    return False
            else:
                ok = True
    return ok


@dataclass
class Principal:
    """A role, user or group and everything that decides what it may do."""
    arn: str
    kind: str
    address: str
    name: str
    trust: list[dict] = field(default_factory=list)
    policies: list = field(default_factory=list)  # tfmodel.Document
    boundary: list[Statement] | None = None
    groups: list[str] = field(default_factory=list)
    tags: dict = field(default_factory=dict)


# ---- what a reviewer should see first ------------------------------------------
_POWER = re.compile(r"iam|authorization|secret|password|key|credential|token|actas|passrole", re.I)
_LOOKS = re.compile(r"(^|[.:/])(get|list|describe|read|search|lookup|view|check|batchget)[^./:]*$", re.I)


def rank(action: str) -> tuple:
    """The permissions a reviewer should see first: those that hand out access, then deletes, then the rest."""
    if _LOOKS.search(action):
        return 3, action
    return 0 if _POWER.search(action) else 1 if "delete" in action.lower() else 2, action


def severe(action: str) -> bool:
    """Worth taking away even when it is the only thing nobody uses."""
    return rank(action)[0] < 2
