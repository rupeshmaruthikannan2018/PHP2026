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

import json
import re
import sys
import threading
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from math import comb
from typing import Callable, Iterable

from .datasets import locked
from .replay import BlockedTool, CheckError, Harness, ReplayDrift, _finish, offline, replay
from .trace import UNJUDGED, Run, _arguments, mark, text_of, tool_calls


# --- reading a conversation

@dataclass
class Call:
    name: str
    args: dict
    result: str = ""
    lines: list[str] = field(default_factory=list)  # one per thing listed in the result


def _readable(text: str) -> tuple[str, list[str]]:
    """A tool result as plain text, and the things it lists. JSON becomes "key value, key value"."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, (dict, list)):
        return text, text.splitlines()
    things: list[dict] = []

    def walk(node):
        if isinstance(node, dict):
            flat = {k: v for k, v in node.items() if not isinstance(v, (dict, list))}
            if flat:
                things.append(flat)
        for child in (node.values() if isinstance(node, dict) else node):
            if isinstance(child, (dict, list)):
                walk(child)

    walk(data)
    word = lambda v: v if isinstance(v, str) else json.dumps(v)
    return ("\n".join(", ".join(f"{k} {word(v)}" for k, v in t.items()) for t in things),
            [" ".join(word(v) for v in t.values()) for t in things])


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
                request += _spaced(text_of(m)) + "\n"
            elif m.get("role") == "assistant":
                for c in m.get("tool_calls") or []:
                    args = _arguments(c["function"].get("arguments"))
                    call = Call(c["function"]["name"], args if isinstance(args, dict) else {})
                    calls.append(call)
                    by_id[c.get("id")] = call
            elif m.get("role") == "tool" and m.get("tool_call_id") in by_id:
                call = by_id[m["tool_call_id"]]
                call.result, call.lines = _readable(_spaced(text_of(m)))
        return cls(request, calls)

    def about(self, tool: str, args: dict) -> str:
        """The latest answer that came from asking about the same thing."""
        # Another tool taking the same number under the same name marks it as a code. An amount is not one.
        shared = {key for call in self.calls if call.name != tool for key in call.args}
        values = {v for v in _names(args) if "=" not in v or v.split("=")[0] in shared or v in args.values()}
        for call in reversed(self.calls):
            if values & _names(call.args):
                return call.result
        return ""

    def listed(self) -> list[tuple[str, str]]:
        """(code, the rest of the line) for each line of a tool result that is about one thing."""
        out = []
        for line in (line for call in self.calls for line in call.lines):
            # A plain number is only taken for a code when the line has no better one.
            codes = CODE.findall(line) or NUMBER.findall(line)
            if len(codes) == 1:
                out.append((codes[0], line.replace(codes[0], "")))
        return out

    def codes(self, args: dict) -> set[str]:
        """The arguments that name a thing, as opposed to an amount or a setting."""
        numbers = {code for code, _ in self.listed()}
        return {str(v) for v in args.values() if not isinstance(v, bool) and isinstance(v, (str, int))
                and (CODE.fullmatch(str(v)) or str(v) in numbers)}

    def topics(self) -> set[str]:
        """Codes the request is about: named in it, or listed beside words from it."""
        request, listed = EMAIL.sub("", self.request), self.listed()
        found = set(CODE.findall(request)) | (set(NUMBER.findall(request)) & {code for code, _ in listed})
        asked = _words(self.request)
        for code, rest in listed:
            label = _words(rest)
            if label and label <= asked:
                found.add(code)
        return found

    def sentence(self, tool: str, args: dict) -> set[str]:
        """Words of the one sentence in the request that is about the same thing, if that is clear."""
        codes = self.codes(args)
        lines = [line for c in self.calls for line in c.lines if any(code in line for code in codes)]
        known = _words(" ".join([self.about(tool, args), *lines]))
        ranked = []
        for text in SENTENCE.split(self.request):
            words = _words(text)
            ranked.append(((any(code in text for code in codes), len(words & known)), words))
        ranked.sort(key=lambda r: r[0], reverse=True)
        if not ranked or ranked[0][0] == (False, 0) or len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
            return set()
        return ranked[0][1]

    def covered(self, tools: tuple) -> str | None:
        """Whether all, some or none of the things asked about have had one of these tools used on them."""
        topics = self.topics()
        used = {v for c in self.calls if c.name in tools and not _went_wrong(c.result) for v in _values(c.args)}
        return None if not topics else "all" if topics <= used else "some" if topics & used else "none"


def _chars(*kinds: str, scripts: tuple = ("",)) -> str:
    """A regular expression character set with every character of these Unicode kinds, and scripts if given."""
    spans: list[list[int]] = []
    for n in range(sys.maxunicode + 1):
        if unicodedata.category(chr(n)).startswith(kinds) and unicodedata.name(chr(n), "").startswith(scripts):
            if spans and spans[-1][1] == n - 1:
                spans[-1][1] = n
            else:
                spans.append([n, n])
    return "".join(re.escape(chr(a)) if a == b else f"{re.escape(chr(a))}-{re.escape(chr(b))}" for a, b in spans)


# Letters of any language, with the marks that Tamil, Hindi, Arabic and others put on them.
LETTER = f"[{_chars('L', 'M')}]"
# Writing systems that put no spaces between words. There, neighbouring characters stand in for words.
UNSPACED = f"[{_chars('L', 'M', scripts=('CJK', 'HIRAGANA', 'KATAKANA', 'THAI', 'LAO', 'KHMER', 'MYANMAR'))}]"
MONEY = f"[{_chars('Sc')}]"
WORD = re.compile(f"{LETTER}+")
JOINED = re.compile(f"{UNSPACED}+")
EDGE = re.compile(rf"(?<={UNSPACED})(?=[A-Za-z0-9]|{MONEY})|(?<=[A-Za-z0-9])(?={UNSPACED})")
SENTENCE = re.compile(rf"[.!?\n]+(?:\s|$|(?={UNSPACED}))|[\u0964\u0965\u3002\uff01\uff1f\u061f\u06d4]")
EMAIL = re.compile(r"\S+@\S+")
CODE = re.compile(r"\b(?=[^\W\d_-]*[\w-]*\d)(?=[\d-]*[^\W\d_])[\w-]{4,}\b")
NUMBER = re.compile(rf"(?<![\w.,-])(?<!{MONEY})\d{{3,}}(?![\w-]|[.,]\d)")
UNIT_AFTER = re.compile(rf"(?<![\w.])(?<!{MONEY})(\d+(?:\.\d+)?) ({LETTER}+(?: {LETTER}+)?)")
NAME_BEFORE = re.compile(rf"""((?:{LETTER}|_)+)["']?[\s:=]+{MONEY}?(\d+(?:\.\d+)?)\b""")
JOINED_AFTER = re.compile(rf"(?<![\w.])(?<!{MONEY})(\d+(?:\.\d+)?) ?({UNSPACED}+)")
JOINED_BEFORE = re.compile(rf"""({UNSPACED}+)["']?[\s:=\uff1a]*{MONEY}?(\d+(?:\.\d+)?)\b""")


def _spaced(text: str) -> str:
    """Split codes and numbers from the words around them where a language would not: "\u8ba2\u5355A8626" is a word and a code."""
    return EDGE.sub(" ", text)


def _pieces(run: str, shortest: int = 2, longest: int = 4) -> set[str]:
    """Every stretch of 2 to 4 neighbouring characters."""
    return {run[i:i + n] for n in range(shortest, longest + 1) for i in range(len(run) - n + 1)} or {run}


def _names(args: dict) -> set[str]:
    """Values two calls can share when they are about the same thing. A number only counts under the same name."""
    out = set()
    for key, v in args.items():
        if isinstance(v, str) and v:
            out.add(v)
        if not isinstance(v, bool) and (isinstance(v, int) or isinstance(v, str) and v.isdigit()):
            out.add(f"{key}={v}")
    return out


def _values(args: dict) -> set[str]:
    return {str(v) for v in args.values() if isinstance(v, (str, int))}


def _went_wrong(result: str) -> bool:
    return result.lstrip().lower().startswith("error")


def _words(text: str) -> set[str]:
    text = text.lower()
    joined = {pair for run in JOINED.findall(text) for pair in _pieces(run, longest=2)}
    return joined | {w for w in WORD.findall(JOINED.sub(" ", text)) if len(w) > 2}


def _phrases(text: str) -> set[str]:
    """Pairs of neighbouring words within one clause, such as "status shipped"."""
    out = set()
    for clause in re.split(r"[,.;:\n\u060c\u3001\u3002\uff01\uff0c\uff1a\uff1b\uff1f]", text.lower()):
        for run in JOINED.findall(clause):
            out |= _pieces(run)
        words = JOINED.sub(" . ", clause).split()
        out |= {f"{a} {b}" for a, b in zip(words, words[1:]) if WORD.fullmatch(a) and WORD.fullmatch(b)}
    return out


def _numbers(text: str) -> dict[str, float]:
    """Numbers with a unit after them, such as {"days ago": 12}."""
    out = {unit.lower(): float(n) for n, unit in UNIT_AFTER.findall(text) if not JOINED.match(unit)}
    for n, run in JOINED_AFTER.findall(text):
        out |= {run[:size]: float(n) for size in range(min(2, len(run)), min(4, len(run)) + 1)}
    return out


def _labelled(text: str) -> dict[str, float]:
    """Numbers with a name before them, such as {"total": 84} from "total $84" or '"total": 84'."""
    out = {label.lower(): float(n) for label, n in NAME_BEFORE.findall(text) if not JOINED.search(label)}
    for run, n in JOINED_BEFORE.findall(text):
        out |= {run[-size:]: float(n) for size in range(min(2, len(run)), min(4, len(run)) + 1)}
    return out


def _measures(text: str) -> dict[str, float]:
    return {**_labelled(text), **_numbers(text)}


def _share(name: str, args: dict, key: str, facts: "Facts", label: str) -> float | None:
    try:
        return round(float(args[key]) / _labelled(facts.about(name, args))[label], 3)
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None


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
            "share": lambda: f"In {t}, {d[0]} must be {' or '.join(f'{x:g}' for x in d[2:])} \u00d7 \u201c{d[1]}\u201d.",
            "share_when": lambda: f"In {t}, {d[0]} must be {d[3]:g} \u00d7 \u201c{d[1]}\u201d if the request says \u201c{d[2]}\u201d about it, and {d[4]:g} \u00d7 if not.",
            "share_if": lambda: f"In {t}, {d[0]} must be {d[3]:g} \u00d7 \u201c{d[1]}\u201d if the latest answer about it says \u201c{d[2]}\u201d, and {d[4]:g} \u00d7 if not.",
            "not_just_say": lambda: f"Do not just say \u201c{d[0]}\u201d. Do it now with a tool.",
            "covers": lambda: f"Call {t} with {d[0]} = {d[1]!r} only when {d[2]} of the things in the request had one of: {', '.join(d[3:])}.",
        }[self.kind]()

    def allows(self, facts: Facts, name: str, args: dict) -> bool:
        if name != self.tool:
            return True
        d = self.detail
        if self.kind == "needs_call":
            return any(c.name == d[0] and _names(c.args) & _names(args) for c in facts.calls)
        if self.kind == "needs_phrase":
            return d[0] in _phrases(facts.about(name, args))
        if self.kind == "number_range":
            value = _measures(facts.about(name, args)).get(d[0])
            return value is None or d[1] <= value <= d[2]
        if self.kind == "no_repeat":
            return not any(c.name == name and c.args == args for c in facts.calls)
        if self.kind == "on_topic":
            topics = facts.topics()
            return not topics or facts.codes(args) <= topics
        if self.kind == "finished":
            used = set().union(*(_values(c.args) for c in facts.calls)) if facts.calls else set()
            return facts.topics() <= used
        if self.kind in ("share", "share_when", "share_if"):
            share = _share(name, args, d[0], facts, d[1])
            if share is None or self.kind == "share":
                return share is None or share in d[2:]
            words = facts.sentence(name, args) if self.kind == "share_when" else _words(facts.about(name, args))
            return not words or share == (d[3] if d[2] in words else d[4])
        if str(args.get(d[0])) != d[1]:
            return True
        if self.kind == "covers":
            return facts.covered(d[3:]) in (None, d[2])
        before = {c.name for c in facts.calls}
        return d[2] not in before if self.kind == "not_after" else bool(before & set(d[2:]))

    def to_dict(self) -> dict:
        return {"kind": self.kind, "tool": self.tool, "detail": list(self.detail), "text": self.text}

    @classmethod
    def from_dict(cls, data: dict) -> "Rule":
        return cls(data["kind"], data["tool"], tuple(data["detail"]))


def broken_rules(rules: Iterable[Rule], messages: list[dict], response: dict) -> list[Rule]:
    facts, actions = Facts.read(messages), tool_calls(response)
    if not actions:
        return [r for r in rules if r.kind == "not_just_say" and r.detail[0] in _phrases(text_of(response))]
    return [r for r in rules for name, args in actions if not r.allows(facts, name, args if isinstance(args, dict) else {})]


class Guarded:
    """A model with rules in front of it. A blocked decision is asked for again.

    With ``explain`` the model is told which rule it broke. That is for models
    that would only repeat themselves; the note is not kept in the conversation.
    If every try is blocked the last one goes through: a rule may delay the
    agent but never leaves it without an answer. ``blocked`` counts the stops.
    """

    def __init__(self, model, rules: list[Rule], tries: int = 6, explain: bool = False, look: Callable[[list], None] | None = None):
        self.model, self.rules, self.tries, self.explain = model, list(rules), tries, explain
        self.name = f"{getattr(model, 'name', '')} with rules".strip()
        self.look = look  # is shown the agent's tools once, to say whether the rules still fit them
        self.blocked: Counter = Counter()
        self._lock = threading.Lock()

    def about(self) -> dict:
        return {"rules": [r.text for r in self.rules], "explain": self.explain}

    def __call__(self, messages, tools=None, seed=None, **params) -> dict:
        with self._lock:
            look, self.look = self.look, None
        if look:
            look(tools or [])
        note: list[dict] = []
        for attempt in range(self.tries):
            again = seed if seed is None or not attempt else seed + attempt * 1_000_003
            reply = self.model(messages + note, tools=tools, seed=again, **params)
            broken = broken_rules(self.rules, messages, reply)
            if not broken:
                break
            with self._lock:
                self.blocked.update(r.text for r in broken)
            if self.explain:
                # Only the rule itself: small models copy a longer note instead of following it.
                note = [{"role": "user", "content": " ".join(dict.fromkeys(r.text for r in broken))}]
        return reply


# --- suggesting rules from proven mistakes

def _decisions(messages: list[dict]) -> list[tuple[Facts, str, dict]]:
    return [(Facts.read(messages[:i]), name, args if isinstance(args, dict) else {})
            for i, m in enumerate(messages) if m.get("role") == "assistant" for name, args in tool_calls(m)]


def conversation(run: Run) -> list[dict]:
    return run.steps[-1].messages + [run.steps[-1].response] if run.steps else []


def suggest(lessons: list[dict], passed: list[Run], min_hits: int = 3, max_false: float = 0.05,
            failed: list[Run] = (), harness: Harness | None = None) -> list[dict]:
    """Rules that would have stopped several proven mistakes and few good decisions.

    A small overlap with good decisions is allowed here because ``prove`` measures the harm.
    ``failed`` runs add words the agent ends with instead of acting and, with a
    ``harness`` to try tools in, checks that it could make but never does.
    """
    # Runs saved by a proven fix are good runs too, and the only good ones for what the agent usually gets wrong.
    good = [d for talk in [*map(conversation, passed), *(l.get("repaired") or [] for l in lessons)] for d in _decisions(talk)]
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
        phrases = Counter(p for f, a in uses for p in _phrases(f.about(tool, a)))
        ideas |= {Rule("needs_phrase", tool, (p,)) for p, n in phrases.items() if n >= 0.99 * len(uses)}
        units: dict[str, list[float]] = {}
        for f, a in uses:
            for unit, value in _measures(f.about(tool, a)).items():
                units.setdefault(unit, []).append(value)
        ideas |= {Rule("number_range", tool, (u, min(v), max(v))) for u, v in units.items() if len(v) >= 20}
        ideas |= _share_rules(tool, uses)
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
        ideas |= _cover_rules(tool, by_value)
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
    return kept + _empty_words(passed, failed, min_hits) + (_untried_checks(harness, passed, failed, min_hits) if harness else [])


def _empty_words(passed: list[Run], failed: list[Run], min_hits: int) -> list[dict]:
    """Runs that end in words where they should have acted, such as "I will book it".

    The telling words are not listed anywhere: they are the ones failed runs end
    with much more often than good runs do, in whatever language that is.
    """
    last = [[_phrases(text_of(r.steps[-1].response)) if r.steps and not tool_calls(r.steps[-1].response) else set()
             for r in runs] for runs in (failed, passed)]
    found: list[dict] = []
    while len(found) < 2:
        bad, good = (Counter(p for phrases in part for p in phrases) for part in last)
        shares = {p: (n / len(failed) - good[p] / max(1, len(passed)), len(p), p) for p, n in bad.items()
                  if n >= min_hits and n / len(failed) >= 1.5 * good[p] / max(1, len(passed))}
        if not shares:
            break
        phrase = max(shares.values())[2]
        found.append({"rule": Rule("not_just_say", "", (phrase,)), "hits": bad[phrase], "mistakes": len(failed),
                      "false": good[phrase], "good": len(passed)})
        last = [[set() if phrase in phrases else phrases for phrases in part] for part in last]
    return found


def _state(value, seen: tuple = ()) -> object:
    """Everything inside a sandbox in a form that can be compared. Raises TypeError at anything it cannot look into."""
    if value is None or isinstance(value, (bool, int, float, str, bytes)):
        return value
    if callable(getattr(value, "state", None)):  # a sandbox may say itself what is in it
        return _state(value.state(), seen)
    if id(value) in seen:
        return "again"
    seen = (*seen, id(value))
    if isinstance(value, dict):
        return [(repr(k), _state(v, seen)) for k, v in value.items()]
    if isinstance(value, (list, tuple)):
        return [_state(v, seen) for v in value]
    if isinstance(value, (set, frozenset)):
        return sorted(map(repr, value))
    if hasattr(value, "__dict__") and not callable(value):
        return [type(value).__name__, _state(vars(value), seen)]
    raise TypeError(f"cannot look inside {type(value).__name__}")


def only_looks(harness: Harness, task, tool: str, args: dict, actor: str, actor_args: dict) -> bool:
    """Try a tool in a fresh sandbox and see whether it leaves everything as it was.

    ``actor`` is a tool that should change something. If its change cannot be
    seen, the sandbox keeps its state out of sight and nothing is concluded.
    """
    if {tool, actor} & harness.irreversible:
        return False
    world = harness.world(task)
    try:
        with offline(harness):
            before = _state(world)
            _finish(harness.call_tool(world, tool, args))
            between = _state(world)
            _finish(harness.call_tool(world, actor, actor_args))
            return before == between != _state(world)
    except Exception:
        return False


def _untried_checks(harness: Harness, passed: list[Run], failed: list[Run], min_hits: int) -> list[dict]:
    """"Look before you act" rules for a tool the agent has but does not use first.

    Neither good runs nor proven mistakes can suggest these: when nobody ever
    looks, the good runs were lucky and no restart finds a better decision. So
    they are guesses from the tool list, few of them, and the replays decide.
    """
    accepts: dict[str, set] = {}
    for run in failed[:20]:
        for tool in run.steps[0].tools if run.steps else []:
            about = tool.get("function", {})
            accepts[about.get("name")] = set((about.get("parameters") or {}).get("properties") or {})
    good = [d for run in passed for d in _decisions(conversation(run))]
    tried = [(run, d) for run in failed for d in _decisions(conversation(run))]
    bad = [d for _, d in tried]
    ideas = []
    for tool, count in Counter(name for _, name, _ in bad).most_common():
        uses = [(f, a) for f, n, a in good + bad if n == tool]
        looked = sum(any(c.name != tool and _names(c.args) & _names(a) for c in f.calls) for f, a in uses)
        if count < min_hits or looked > 0.5 * len(uses):
            continue
        for other, fields in accepts.items():
            if other == tool or not fields or not fields <= accepts.get(tool, set()):
                continue
            trials = [(run.task, {k: v for k, v in a.items() if k in fields}, a) for run, (_, n, a) in tried if n == tool][:5]
            if any(only_looks(harness, task, other, part, tool, a) for task, part, a in trials):
                rule = Rule("needs_call", tool, (other,))
                hits, false = (sum(not rule.allows(*d) for d in group if d[1] == tool) for group in (bad, good))
                ideas.append({"rule": rule, "hits": hits, "mistakes": len(bad), "false": false,
                              "good": sum(n == tool for _, n, _ in good)})
    return ideas[:3]


def _share_rules(tool: str, uses: list[tuple[Facts, dict]]) -> set[Rule]:
    """A number the agent must give that is a fixed share of a number it has read."""
    ideas = set()
    for key in {k for _, a in uses for k, v in a.items() if isinstance(v, (int, float)) and not isinstance(v, bool)}:
        for label in {x for f, a in uses for x in _labelled(f.about(tool, a))}:
            seen = [(s, f.sentence(tool, a), _words(f.about(tool, a))) for f, a in uses if (s := _share(tool, a, key, f, label)) is not None]
            counts = Counter(s for s, _, _ in seen)
            shares = [s for s, n in counts.items() if n >= 10]
            if len(seen) < 0.95 * len(uses) or not 1 <= len(shares) <= 2 or sum(counts[s] for s in shares) < 0.95 * len(seen):
                continue
            ideas.add(Rule("share", tool, (key, label, *sorted(shares))))
            if len(shares) < 2:
                continue
            for kind, column in (("share_when", 1), ("share_if", 2)):
                clear = [(row[0], row[column]) for row in seen if row[column]]
                options = [(sum((s == a) if w in words else (s == b) for s, words in clear), len(w), w, a, b)
                           for w in {w for _, words in clear for w in words} for a, b in (shares, shares[::-1])]
                if options and max(options)[0] >= 0.95 * len(clear):
                    _, _, word, a, b = max(options)
                    ideas.add(Rule(kind, tool, (key, label, word, a, b)))
    return ideas


def _cover_rules(tool: str, by_value: dict[tuple, list[Facts]]) -> set[Rule]:
    """An answer that sums up the work, such as "done", tied to how much of the request was acted on.

    The tools that count as acting are the ones never used before one of the answers.
    """
    ideas = set()
    for key in {k for k, _ in by_value}:
        cases = {v: f for (k, v), f in by_value.items() if k == key and len(f) >= 20}
        tools = {v: {c.name for f in facts for c in f.calls if not _went_wrong(c.result)} for v, facts in cases.items()}
        everything = set().union(*tools.values()) if tools else set()
        for unused in {tuple(sorted(everything - t)) for t in tools.values()} - {()}:
            for value, facts in cases.items():
                kinds = Counter(k for f in facts if (k := f.covered(unused)))
                if kinds and kinds.most_common(1)[0][1] >= 0.95 * sum(kinds.values()):
                    ideas.add(Rule("covers", tool, (key, value, kinds.most_common(1)[0][0], *unused)))
    return ideas


# --- proving them

ROUNDS = (1, 3)  # replays of each run on each side: first, and more if still undecided
WORTH = 4  # a rule must save at least this many failed runs for every good run it spoils

@dataclass
class RuleProof:
    rule: Rule
    hits: int                     # mistakes it would have stopped
    failures: int = 0             # replays of failed runs on each side
    fixed_on: int = 0             # of those, saved with the rule on
    fixed_off: int = 0            # saved by a plain retry from the same step
    passing: int = 0              # replays, on each side, of passed runs where it would have stepped in
    kept_on: int = 0
    kept_off: int = 0
    stops_failed: int = 0         # recorded failed runs in which it would have stepped in
    stops_passed: int = 0         # the same for runs that passed
    unseen: int = 0               # pairs left out because one side could not be replayed
    spoiled: list[str] = field(default_factory=list)  # good runs that failed with it and not without it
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
          alpha: float = 0.05, workers: int = 16, seed: int = 3,
          explain: bool = False, worth: float = WORTH, each: Callable | None = None) -> list[RuleProof]:
    """Replay every run in which a rule would have stepped in, with the rule and without it.

    Both sides use the same random seeds, and a plain retry is the control. Each
    run is replayed once, then three more times if that is promising but not
    enough. The two looks share ``alpha``, as do the rules.
    """
    def outcome(job) -> bool | None:
        run, at, chosen, job_seed = job
        try:
            return replay(harness, run, chosen, at, seed=job_seed).passed
        except (ReplayDrift, BlockedTool, CheckError):
            return None

    bar = alpha / len(suggestions) / len(ROUNDS) if suggestions else 0
    job_seed = seed * 1_000_000
    proofs = []
    for item in suggestions:
        rule = item["rule"]
        cases = [(run, at) for run in runs if (at := _fires_at(rule, run)) is not None]
        failed = [c for c in cases if not c[0].passed][:limit]
        proof = RuleProof(rule, item["hits"], stops_failed=sum(not c[0].passed for c in cases),
                          stops_passed=sum(c[0].passed for c in cases))
        cases = failed + [c for c in cases if c[0].passed][:limit]
        guarded = Guarded(model, [rule], explain=explain)
        saved = [[0, 0, 0] for _ in cases]  # for each run: passes with the rule, passes without, pairs
        for look, extra in enumerate(ROUNDS):
            jobs = []
            for _ in range(extra):
                for run, at in cases:
                    job_seed += 1
                    jobs += [(run, at, guarded, job_seed), (run, at, model, job_seed)]
            with ThreadPoolExecutor(workers) as pool:
                results = list(pool.map(outcome, jobs))
            for n, pair in enumerate(zip(results[::2], results[1::2])):
                if None in pair:
                    proof.unseen += 1
                    continue
                for i, value in enumerate((*pair, 1)):
                    saved[n % len(cases)][i] += value
            broken, good = saved[:len(failed)], saved[len(failed):]
            proof.fixed_on, proof.fixed_off, proof.failures = (sum(c[i] for c in broken) for i in range(3))
            proof.kept_on, proof.kept_off, proof.passing = (sum(c[i] for c in good) for i in range(3))
            proof.spoiled = [run.id for (run, _), c in zip(cases[len(failed):], good) if c[0] < c[1]][:20]
            # Replays of one run are alike, so each run gets one vote however often it was replayed.
            proof.p_value = sign_test(sum(a > b for a, b, _ in broken), sum(b > a for a, b, _ in broken))
            total = proof.unseen + proof.failures + proof.passing
            if proof.unseen > 0.2 * total:
                # Which runs can be replayed may depend on the rule, so the rest would not be a fair sample.
                proof.reason = "Too many of these runs could not be replayed, for example because a tool cannot be undone."
                break
            if proof.p_value <= bar:
                gained = (proof.fixed_on - proof.fixed_off) / proof.failures * proof.stops_failed
                lost = (proof.kept_off - proof.kept_on) / max(1, proof.passing) * proof.stops_passed
                if gained >= worth * lost:
                    proof.accepted, proof.reason = True, "It saved failed runs that a plain retry did not, and passing runs did no worse."
                    if lost > 0:
                        proof.reason = f"It saves {gained / lost:.1f} failed runs, that a plain retry does not, for every good run it spoils."
                    break
                proof.reason = f"It saves {gained / lost:.1f} failed runs for every good run it spoils; {worth:g} are needed."
                continue
            proof.reason = "It did not beat a plain retry clearly enough."
            if proof.fixed_on <= proof.fixed_off:
                break
        proofs.append(proof)
        if each:
            each(proof)
    return proofs


def learn(harness: Harness, model, store, workers: int = 16, limit: int = 60, explain: bool = False,
          worth: float = WORTH, each: Callable | None = None) -> list[RuleProof]:
    """Suggest and prove rules from everything in a store, and save the outcome there."""
    from .rulebook import propose

    aside = locked(store)
    runs = [store.get(row["id"]) for row in store.list(limit=5_000) if row["status"] != UNJUDGED and mark(row["task"]) not in aside]
    found = suggest([l for l in store.lessons() if mark(l["prefix"]["task"]) not in aside], [r for r in runs if r.passed], failed=[r for r in runs if not r.passed],
                    harness=harness)
    done: list[RuleProof] = []

    def finished(proof: RuleProof) -> None:
        done.append(proof)
        store.save_rules([p.to_dict() for p in done])  # an outage later on loses nothing that was proven
        if each:
            each(proof)

    if not found:
        store.save_rules([])
    # Runs captured from outside can suggest a rule, but only recorded ones can be replayed to prove it.
    proofs = prove(harness, model, found, [r for r in runs if r.source == "recorded"], limit, workers=workers, explain=explain, worth=worth, each=finished)
    propose(store, [p.to_dict() for p in proofs], runs, explain)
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
