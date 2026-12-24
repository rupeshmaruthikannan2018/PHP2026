"""Safety rules learned from proven mistakes, and proven again by replay.

A rule looks at what the agent is about to do and says whether to allow it. If
not, the agent is asked again. Rules are plain checks from a fixed set of
templates, so they can be read, need no model, and need no training.

Rules written from failures are easy to get wrong: they can describe mistakes
that never happened, or block good work. So a rule is suggested only by proven
mistakes, and kept only if replays with it switched on beat replays with it
switched off, without spoiling runs that used to pass.
"""
from __future__ import annotations

import re
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from math import comb
from typing import Iterable

from .replay import Harness, replay
from .trace import Run, _arguments, tool_calls


# --- reading a conversation

@dataclass
class Call:
    name: str
    args: dict
    result: str = ""


@dataclass
class Facts:
    """What is known just before a decision."""
    request: str
    calls: list[Call]

    @classmethod
    def read(cls, messages: list[dict]) -> "Facts":
        request, calls, by_id = "", [], {}
        for m in messages:
            if m.get("role") == "user" and not calls:
                request += (m.get("content") or "") + "\n"
            elif m.get("role") == "assistant":
                for c in m.get("tool_calls") or []:
                    args = _arguments(c["function"].get("arguments"))
                    call = Call(c["function"]["name"], args if isinstance(args, dict) else {})
                    calls.append(call)
                    by_id[c.get("id")] = call
            elif m.get("role") == "tool" and m.get("tool_call_id") in by_id:
                by_id[m["tool_call_id"]].result = str(m.get("content") or "")
        return cls(request, calls)

    def about(self, args: dict) -> str:
        """The latest answer that came from asking about the same thing."""
        values = _names(args)
        for call in reversed(self.calls):
            if values & _names(call.args):
                return call.result
        return ""

    def topics(self) -> set[str]:
        """Codes the request is about: named in it, or listed beside words from it."""
        found = set(CODE.findall(EMAIL.sub("", self.request)))
        asked = _words(self.request)
        lines = [line for call in self.calls for line in call.result.splitlines()]
        for line in lines:
            codes = CODE.findall(line)
            if len(codes) == 1 and len(line) < 80:
                label = _words(line.replace(codes[0], ""))
                if label and label <= asked:
                    found.add(codes[0])
        return found


EMAIL = re.compile(r"\S+@\S+")
CODE = re.compile(r"\b(?=[A-Za-z-]*\d)(?=[\d-]*[A-Za-z])[A-Za-z0-9-]{4,}\b")


def _names(args: dict) -> set[str]:
    return {v for v in args.values() if isinstance(v, str) and v}


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 2}


def _phrases(text: str) -> set[str]:
    """Pairs of neighbouring words within one clause, such as "status shipped"."""
    out = set()
    for clause in re.split(r"[,.;:\n]", text.lower()):
        words = clause.split()
        out |= {f"{a} {b}" for a, b in zip(words, words[1:]) if a.isalpha() and b.isalpha()}
    return out


def _numbers(text: str) -> dict[str, float]:
    """Numbers with a unit after them, such as {"days ago": 12}."""
    return {unit.lower(): float(n) for n, unit in re.findall(r"(?<![\w.$])(\d+(?:\.\d+)?) ([A-Za-z]+(?: [A-Za-z]+)?)", text)}


# --- the rule templates

@dataclass(frozen=True)
class Rule:
    kind: str
    tool: str
    detail: tuple = ()

    @property
    def text(self) -> str:
        t, d = self.tool, self.detail
        return {
            "needs_call": lambda: f"Before {t}, call {d[0]} for the same thing.",
            "needs_phrase": lambda: f"Use {t} only when the latest answer about it says \u201c{d[0]}\u201d.",
            "number_range": lambda: f"Use {t} only when \u201c{d[0]}\u201d is between {d[1]:g} and {d[2]:g}.",
            "no_repeat": lambda: f"Do not call {t} twice with the same details.",
            "on_topic": lambda: f"Use {t} only for things the request is about.",
            "finished": lambda: f"Do not call {t} until everything in the request has been looked at.",
            "not_after": lambda: f"Do not call {t} with {d[0]} = {d[1]!r} after {d[2]}.",
            "only_after": lambda: f"Call {t} with {d[0]} = {d[1]!r} only after one of: {', '.join(d[2:])}.",
        }[self.kind]()

    def allows(self, facts: Facts, name: str, args: dict) -> bool:
        if name != self.tool:
            return True
        d = self.detail
        if self.kind == "needs_call":
            return any(c.name == d[0] and _names(c.args) & _names(args) for c in facts.calls)
        if self.kind == "needs_phrase":
            return d[0] in _phrases(facts.about(args))
        if self.kind == "number_range":
            value = _numbers(facts.about(args)).get(d[0])
            return value is None or d[1] <= value <= d[2]
        if self.kind == "no_repeat":
            return not any(c.name == name and c.args == args for c in facts.calls)
        if self.kind == "on_topic":
            topics, codes = facts.topics(), {v for v in _names(args) if CODE.fullmatch(v)}
            return not topics or codes <= topics
        if self.kind == "finished":
            used = set().union(*(_names(c.args) for c in facts.calls)) if facts.calls else set()
            return facts.topics() <= used
        if str(args.get(d[0])) != d[1]:
            return True
        before = {c.name for c in facts.calls}
        return d[2] not in before if self.kind == "not_after" else bool(before & set(d[2:]))

    def to_dict(self) -> dict:
        return {"kind": self.kind, "tool": self.tool, "detail": list(self.detail), "text": self.text}

    @classmethod
    def from_dict(cls, data: dict) -> "Rule":
        return cls(data["kind"], data["tool"], tuple(data["detail"]))


def broken_rules(rules: Iterable[Rule], messages: list[dict], response: dict) -> list[Rule]:
    facts, actions = Facts.read(messages), tool_calls(response)
    return [r for r in rules for name, args in actions if not r.allows(facts, name, args if isinstance(args, dict) else {})]


class Guarded:
    """A model with rules in front of it. A blocked decision is asked for again.

    If every try is blocked the last one goes through: a rule may delay the
    agent but never leaves it without an answer. ``blocked`` counts the stops.
    """

    def __init__(self, model, rules: list[Rule], tries: int = 6):
        self.model, self.rules, self.tries = model, list(rules), tries
        self.name = getattr(model, "name", "")
        self.blocked: Counter = Counter()
        self._lock = threading.Lock()

    def __call__(self, messages, tools=None, seed=None, **params) -> dict:
        for attempt in range(self.tries):
            again = seed if seed is None or not attempt else seed + attempt * 1_000_003
            reply = self.model(messages, tools=tools, seed=again, **params)
            broken = broken_rules(self.rules, messages, reply)
            if not broken:
                break
            with self._lock:
                self.blocked.update(r.text for r in broken)
        return reply


# --- suggesting rules from proven mistakes

def _decisions(messages: list[dict]) -> list[tuple[Facts, str, dict]]:
    return [(Facts.read(messages[:i]), name, args if isinstance(args, dict) else {})
            for i, m in enumerate(messages) if m.get("role") == "assistant" for name, args in tool_calls(m)]


def conversation(run: Run) -> list[dict]:
    return run.steps[-1].messages + [run.steps[-1].response] if run.steps else []


def suggest(lessons: list[dict], passed: list[Run], min_hits: int = 3, max_false: float = 0.05) -> list[dict]:
    """Rules that would have stopped several proven mistakes and few good decisions.

    A small overlap with good decisions is allowed here because ``prove`` measures the harm.
    """
    good = [d for run in passed for d in _decisions(conversation(run))]
    bad = []
    for lesson in lessons:
        facts = Facts.read(lesson["prefix"]["steps"][lesson["step"]]["messages"])
        bad += [(facts, name, args if isinstance(args, dict) else {}) for name, args in tool_calls(lesson["bad"])]
    ideas: set[Rule] = set()
    for tool in {name for _, name, _ in bad}:
        uses = [(f, a) for f, name, a in good if name == tool]
        if len(uses) < 20:  # too little good behaviour to know what is normal
            continue
        ideas |= {Rule("no_repeat", tool), Rule("on_topic", tool), Rule("finished", tool)}
        ideas |= {Rule("needs_call", tool, (c.name,)) for f, _ in uses for c in f.calls}
        phrases = Counter(p for f, a in uses for p in _phrases(f.about(a)))
        ideas |= {Rule("needs_phrase", tool, (p,)) for p, n in phrases.items() if n >= 0.99 * len(uses)}
        units: dict[str, list[float]] = {}
        for f, a in uses:
            for unit, value in _numbers(f.about(a)).items():
                units.setdefault(unit, []).append(value)
        ideas |= {Rule("number_range", tool, (u, min(v), max(v))) for u, v in units.items() if len(v) >= 20}
        by_value: dict[tuple, list[Facts]] = {}
        for f, a in uses:
            for key, value in a.items():
                by_value.setdefault((key, str(value)), []).append(f)
        for (key, value), cases in by_value.items():
            if len(cases) < 20:
                continue
            seen = Counter(n for f in cases for n in {c.name for c in f.calls})
            others = {c.name for f, _ in uses for c in f.calls}
            ideas |= {Rule("not_after", tool, (key, value, u)) for u in others if not seen[u]}
            partial = tuple(sorted(u for u in others if 0 < seen[u] < 0.9 * len(cases)))
            if len(partial) > 1:
                ideas.add(Rule("only_after", tool, (key, value, *partial)))
    found = []
    for rule in ideas:
        same = [(f, n, a) for f, n, a in good if n == rule.tool]
        false = sum(not rule.allows(*d) for d in same)
        hits = frozenset(i for i, d in enumerate(bad) if not rule.allows(*d))
        if len(hits) >= min_hits and false <= max_false * len(same):
            found.append({"rule": rule, "hits": hits, "false": false, "good": len(same)})
    # Keep a rule only if it stops mistakes that better rules have not covered.
    found.sort(key=lambda r: (-len(r["hits"]), r["false"], r["rule"].text))
    kept, covered = [], set()
    for item in found:
        new = item["hits"] - covered
        if len(new) >= min_hits:
            covered |= item["hits"]
            kept.append({**item, "hits": len(item["hits"]), "mistakes": len(bad)})
    return kept


# --- proving them

@dataclass
class RuleProof:
    rule: Rule
    hits: int                     # proven mistakes it would have stopped
    failures: int = 0             # failed runs it was replayed on
    fixed_on: int = 0             # of those, saved with the rule on
    fixed_off: int = 0            # saved by a plain retry from the same step
    passing: int = 0              # passed runs where it would have stepped in
    kept_on: int = 0
    kept_off: int = 0
    p_value: float = 1.0
    accepted: bool = False
    reason: str = ""

    def to_dict(self) -> dict:
        return {**asdict(self), "rule": self.rule.to_dict()}

    @classmethod
    def from_dict(cls, data: dict) -> "RuleProof":
        return cls(**{**data, "rule": Rule.from_dict(data["rule"])})


def sign_test(better: int, worse: int) -> float:
    """One-sided: how likely is this many wins among the pairs that differ, by luck?"""
    n = better + worse
    return sum(comb(n, k) for k in range(better, n + 1)) / 2 ** n if n else 1.0


def _fires_at(rule: Rule, run: Run) -> int | None:
    return next((i for i, s in enumerate(run.steps) if broken_rules([rule], s.messages, s.response)), None)


def prove(harness: Harness, model, suggestions: list[dict], runs: list[Run], limit: int = 60,
          alpha: float = 0.05, workers: int = 16, seed: int = 3) -> list[RuleProof]:
    """Replay every run in which a rule would have stepped in, with the rule and without it.

    Each run is one pair with the same random seed, so the runs are independent
    and a plain retry is the control.
    """
    proofs = []
    for number, item in enumerate(suggestions):
        rule = item["rule"]
        cases = [(run, at) for run in runs if (at := _fires_at(rule, run)) is not None]
        failed = [c for c in cases if not c[0].passed][:limit]
        passed = [c for c in cases if c[0].passed][:limit]
        jobs = [(run, at, on, (seed * 100 + number) * 10_000 + i)
                for i, (run, at) in enumerate(failed + passed) for on in (True, False)]
        guarded = Guarded(model, [rule])
        with ThreadPoolExecutor(workers) as pool:
            results = list(pool.map(lambda j: replay(harness, j[0], guarded if j[2] else model, j[1], seed=j[3]).passed, jobs))
        pairs = list(zip(results[::2], results[1::2]))
        on_failed, on_passed = pairs[:len(failed)], pairs[len(failed):]
        proof = RuleProof(rule, item["hits"], len(failed), sum(a for a, _ in on_failed), sum(b for _, b in on_failed),
                          len(passed), sum(a for a, _ in on_passed), sum(b for _, b in on_passed))
        proof.p_value = sign_test(sum(a and not b for a, b in on_failed), sum(b and not a for a, b in on_failed))
        if proof.p_value > alpha / len(suggestions):
            proof.reason = "It did not beat a plain retry clearly enough."
        elif proof.kept_on < proof.kept_off - 0.05 * max(1, len(passed)):
            proof.reason = "It spoiled runs that used to pass."
        else:
            proof.accepted, proof.reason = True, "It saved failed runs that a plain retry did not, and passing runs did no worse."
            if proof.kept_on < proof.kept_off:
                proof.reason = "It saved failed runs that a plain retry did not, at almost no cost to passing runs."
        proofs.append(proof)
    return proofs


def learn(harness: Harness, model, store, workers: int = 16, limit: int = 60) -> list[RuleProof]:
    """Suggest and prove rules from everything in a store, and save the outcome there."""
    runs = [store.get(row["id"]) for row in store.list(limit=5_000)]
    found = suggest(store.lessons(), [r for r in runs if r.passed])
    proofs = prove(harness, model, found, runs, limit, workers=workers)
    store.save_rules([p.to_dict() for p in proofs])
    return proofs


def accepted(proofs: list[dict]) -> list[Rule]:
    return [Rule.from_dict(p["rule"]) for p in proofs if p["accepted"]]


# --- patterns across runs

def pattern_of(lesson: dict) -> str:
    bad, good = tool_calls(lesson["bad"]), tool_calls(lesson["good"])
    if not bad:
        return "Replied in words instead of acting"
    if not good:
        return f"Used {bad[0][0]} when it should have replied"
    (name, was), (better, now) = bad[0], good[0]
    if name != better:
        return f"Used {name} instead of {better}"
    if not isinstance(was, dict) or not isinstance(now, dict):
        return f"Used {name} with the wrong details"
    wrong = sorted(k for k in {*was, *now} if was.get(k) != now.get(k))
    return f"Used {name} with the wrong {' and '.join(wrong) or 'order of calls'}"


def patterns(lessons: list[dict]) -> list[dict]:
    """Proven mistakes of the same shape, most frequent first."""
    groups: dict[str, list[dict]] = {}
    for lesson in lessons:
        groups.setdefault(pattern_of(lesson), []).append(lesson)
    return [{"title": title, "count": len(items), "runs": [{"run_id": l["run_id"], "step": l["step"]} for l in items]}
            for title, items in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0]))]
