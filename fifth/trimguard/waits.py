"""What would settle a doubt. Some need a person, some only a file, and some only time: run it again later and they are gone."""
from __future__ import annotations

from datetime import timedelta

from .events import _time


class Doubt(str):
    """A reason to look closely that also knows what answers it: a day after which newer logs may, or a file to add."""
    until = give = ""


def later(text: str, day) -> Doubt:
    out = Doubt(text)
    out.until = day if isinstance(day, str) else day.isoformat()
    return out


def give(text: str, what: str) -> Doubt:
    out = Doubt(text)
    out.give = what
    return out


def like(text: str, other: str) -> str:
    """The same answer for a longer sentence about it."""
    out = Doubt(text)
    out.until, out.give = getattr(other, "until", ""), getattr(other, "give", "")
    return out


def after(moment: str, days: float) -> str:
    return (_time(moment) + timedelta(days=days)).date().isoformat()


def answer(review) -> dict:
    """What a change waits for. `ask` counts the reasons only a person can settle. Empty for a change without any doubt."""
    if not review:
        return {}
    return {"until": max((getattr(r, "until", "") for r in review), default=""),
            "give": sorted({r.give for r in review if getattr(r, "give", "")}),
            "ask": sum(not getattr(r, "until", "") and not getattr(r, "give", "") for r in review)}


def groups(waits: list[dict]) -> dict:
    """How many changes need a person, a file, or only time."""
    out = {"ask": 0, "give": 0, "until": 0}
    for w in waits:
        if w:
            out["ask" if w["ask"] else "give" if w["give"] else "until"] += 1
    return out


def said(wait: dict) -> str:
    """One sentence, or nothing when somebody has to be asked."""
    if not wait or wait["ask"]:
        return ""
    parts = [f"add {' and '.join(wait['give'])}"] if wait["give"] else []
    parts += [f"run it again with logs up to {wait['until']} or later"] if wait["until"] else []
    return f"Nobody has to be asked for now: {', and '.join(parts)}, and this may settle itself"
