"""Learned rules have versions, and somebody decides which one is in use.

Learning ends with a proposal. The replays behind it are of the very runs it
was learned from, so before it can be approved it has to help on tasks nobody
learned from. An approval says for which model it holds and for how long, and
can be taken back, which brings the version before it back into use.
"""
from __future__ import annotations

import time

from .rules import Rule
from .trace import mark

PROPOSED, APPROVED, REPLACED, WITHDRAWN = "proposed", "approved", "replaced", "withdrawn"
GOOD_FOR = 90  # days


class NotFit(ValueError):
    """These rules may not be used, or not here."""


def tools_of(runs) -> dict[str, str]:
    """What every tool the agent was offered looked like, by name."""
    return {t["function"]["name"]: mark(t["function"]) for r in runs for s in r.steps[:1] for t in s.tools if "name" in t.get("function", {})}


def propose(store, proofs: list[dict], runs: list, explain: bool = False) -> int | None:
    """Keep what learning found as a new version. ``runs`` are the ones it learned from."""
    if not any(p["accepted"] for p in proofs):
        return None
    recorded = [r for r in runs if r.source == "recorded"] or runs
    newest = max(recorded, key=lambda r: r.created)
    return store.save_rulebook({"state": PROPOSED, "proofs": proofs, "explain": explain, "agent": newest.agent, "model": newest.model,
                                "code": newest.made.get("code") or newest.made.get("files"), "tools": tools_of(recorded[:50]),
                                "learned_from": sorted({mark(r.task) for r in runs}), "trials": [], "history": []})


def get(store, number: int) -> dict:
    found = store.rulebook(number)
    if found is None:
        raise ValueError(f"there is no version {number} of the rules; `faultline rulebook` lists them")
    return found


def rules_of(book: dict) -> list[Rule]:
    return [Rule.from_dict(p["rule"]) for p in book["proofs"] if p["accepted"]]


def fresh(book: dict, tasks: list) -> list:
    """The tasks it has not been learned from."""
    known = set(book["learned_from"])
    return [t for t in tasks if mark(t) not in known]


def tried(store, number: int, model: str, comparison: dict, tasks: str) -> dict:
    """Add what a trial on unseen tasks showed. The newest trial of a model counts."""
    book = get(store, number)
    keep = ("before", "after", "better", "worse", "p_value", "verdict", "difference")
    book["trials"].append({"model": model, "tasks": tasks, "when": time.time(), **{k: comparison[k] for k in keep if k in comparison}})
    store.save_rulebook(book, number)
    return book


def trial_for(book: dict, model: str) -> dict | None:
    return next((t for t in reversed(book["trials"]) if t["model"] == model), None)


def helped(trial: dict) -> bool:
    return len(trial["better"]) > len(trial["worse"]) and trial["p_value"] <= 0.05


def approve(store, number: int, days: float = GOOD_FOR, anyway: str = "") -> dict:
    book = get(store, number)
    if book["state"] == APPROVED:
        return book
    if not any(helped(t) for t in book["trials"]) and not anyway.strip():
        raise NotFit(f"version {number} has not been shown to help on tasks it was not learned from. Run `faultline rulebook try {number}` first" if not book["trials"]
                     else f"the trials of version {number} do not show that it helps. Say why it should be used all the same with --anyway REASON")
    current = store.approved_rulebook()
    if current:
        store.save_rulebook({**current, "state": REPLACED, "history": [*current["history"], [time.time(), f"replaced by version {number}"]]}, current["number"])
    book |= {"state": APPROVED, "until": time.time() + days * 86400, "replaces": current and current["number"],
             "history": [*book["history"], [time.time(), f"approved for {days:g} days" + (f", without proof on unseen tasks: {anyway.strip()}" if anyway.strip() else "")]]}
    store.save_rulebook(book, number)
    return book


def undo(store) -> tuple[dict, dict | None]:
    """Take the approval back. What it replaced is in use again."""
    book = store.approved_rulebook()
    if book is None:
        raise ValueError("no rules are in use")
    store.save_rulebook({**book, "state": WITHDRAWN, "history": [*book["history"], [time.time(), "taken back"]]}, book["number"])
    before = store.rulebook(book["replaces"]) if book.get("replaces") else None
    if before:
        store.save_rulebook({**before, "state": APPROVED, "history": [*before["history"], [time.time(), f"in use again, because version {book['number']} was taken back"]]}, before["number"])
    return book, before


def in_use(store, model: str) -> dict:
    """The approved version, if it may be used with this model today."""
    book = store.approved_rulebook()
    if book is None:
        raise NotFit("no rules are approved yet; see `faultline rulebook`")
    number = book["number"]
    if time.time() > book["until"]:
        raise NotFit(f"the approval of version {number} has run out. Models and tools change, so try it again: `faultline rulebook try {number}`, then approve it")
    if any(helped(t) for t in book["trials"]) and not ((trial := trial_for(book, model)) and helped(trial)):
        shown = ", ".join(sorted({t["model"] for t in book["trials"] if helped(t)}))
        raise NotFit(f"version {number} was shown to help {shown}, not {model or 'this model'}. Try it there first: `faultline rulebook try {number}`")
    return book


def renew(store, number: int, days: float = GOOD_FOR) -> dict:
    """Prolong the version in use, after a trial that is newer than its approval."""
    book = get(store, number)
    approved_at = max((when for when, what in book["history"] if what.startswith("approved")), default=0)
    if not any(helped(t) and t["when"] > approved_at for t in book["trials"]):
        raise NotFit(f"try version {number} again first: `faultline rulebook try {number}`")
    book |= {"until": time.time() + days * 86400, "history": [*book["history"], [time.time(), f"approved for another {days:g} days"]]}
    store.save_rulebook(book, number)
    return book


def changed_tools(book: dict, tools: list[dict]) -> list[str]:
    """Tools that look different now from when the rules were learned."""
    now = {t["function"]["name"]: mark(t["function"]) for t in tools or [] if "name" in t.get("function", {})}
    return sorted(name for name, was in book["tools"].items() if now and now.get(name) != was)
