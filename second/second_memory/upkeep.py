"""What in a memory needs a look: values that disagree, notes saved twice, facts nobody confirmed for long.

Nothing here changes a memory by itself. It lists what a person can settle with one tap each.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from . import apps, gate
from .memory import Item, Memory
from .text import anchors, negated, normalise
from .timeparse import iso
from .trust import Origin

AGE = 180 * 86400  # after half a year a fact that can change is worth a question
SAME = 0.965  # how alike two notes must be in meaning to be shown side by side
_LASTING = ("name", "birthday", "blood group", "date of birth")  # these do not go out of date
_CHECKED = "checked"


def _short(i: Item) -> dict[str, Any]:
    return {"id": i.id, "text": i.text, "origin": i.origin, "source": i.source, "saved": iso(i.valid_from), "value": i.value,
            "attribute": i.attribute, "entity": i.entity, "confirmed": i.trust >= 0.8}


def conflicts(m: Memory, space: str) -> list[dict[str, Any]]:
    """Each value that waits because it disagrees with the present one, next to that one."""
    out = []
    for claim in m.items(space, status="contested", limit=500):
        now = next((i for i in reversed(m.history(space, claim.entity, claim.attribute)) if i.status == "active"), None)
        out.append({"claim": _short(claim), "now": _short(now) if now else None})
    return out


def twice(m: Memory, space: str, limit: int = 50) -> list[dict[str, Any]]:
    """Notes that say the same. ``sure`` means word for word; the others only look alike, so nobody merges them unseen."""
    notes = [i for i in m.items(space, status="active", limit=10**9) if i.kind == "note"]
    notes.reverse()  # oldest first: that one stays
    first: dict[str, Item] = {}
    out: list[dict[str, Any]] = []
    rest = []
    for i in notes:
        key = " ".join(normalise(i.text).lower().split()).strip(" .!")
        if key in first:
            out.append({"keep": _short(first[key]), "drop": _short(i), "sure": True})
        else:
            first[key] = i
            rest.append(i)
    if m.embedder and 1 < len(rest) <= 5000:
        import numpy as np

        vectors = b"".join(m.sentence_vectors(space, [(i.id, i.text) for i in rest]))
        matrix = np.frombuffer(vectors, np.float32).reshape(len(rest), -1)
        for start in range(0, len(rest), 500):
            close = matrix[start : start + 500] @ matrix.T
            for a, b in zip(*np.nonzero(close >= SAME), strict=True):
                x, y = rest[start + int(a)], rest[int(b)]
                if start + a < b and anchors(x.text) == anchors(y.text) and negated(x.text) == negated(y.text):
                    out.append({"keep": _short(x), "drop": _short(y), "sure": False})
    return out[:limit]


def merge(m: Memory, space: str, keep: str, drop: str) -> dict[str, Any]:
    """Erase the second of two notes that say the same. What was only read from the second is not lost: it is read again."""
    a, b = m.get(space, keep), m.get(space, drop)
    if a.id == b.id or "fact" in (a.kind, b.kind):
        raise ValueError("choose two different notes")
    if a.trust < b.trust:
        a, b = b, a  # the more trusted note is the one that stays
    known = {(f.entity, f.attribute, f.value.lower()) for f in m.read_from(space, a.id)}
    facts = [f for f in m.read_from(space, b.id) if (f.entity, f.attribute, f.value.lower()) not in known]
    erased = m.cut(space, {b.id: [b.text]})
    for f in facts if a.origin == Origin.USER else []:
        if f.value.lower() in a.text.lower():
            m.confirm(space, a.id, f.entity, f.attribute, f.value)
    return {"kept": a.id, "erased": erased.erased, "verified": erased.verified}


def old(m: Memory, space: str) -> list[dict[str, Any]]:
    """Present facts that may have changed since anyone said or confirmed them."""
    seen: defaultdict[str, float] = defaultdict(float)
    for item_id, at in m.checked(space).items():
        seen[item_id] = at
    now = m.clock()
    facts = [i for i in m.items(space, kind="fact", status="active", limit=10**9)
             if not i.multi and i.attribute not in _LASTING and not m.policy.untrusted(i.trust)
             and now - max(i.valid_from, seen[i.id]) > AGE]
    return [_short(i) for i in sorted(facts, key=lambda i: i.valid_from)]


def overview(m: Memory, space: str) -> dict[str, Any]:
    """The whole state on one page. Every number stands for a list the owner can open."""
    items = [i for i in m.items(space, status="active", limit=10**9)]
    others = [i for i in items if i.kind != "fact" and m.policy.untrusted(i.trust)]
    copies = m.copies(space)
    connected = apps.listed(m, space)
    return {
        "saved": sum(i.kind != "fact" for i in items), "facts": sum(i.kind == "fact" for i in items),
        "conflicts": conflicts(m, space), "twice": twice(m, space), "old": old(m, space)[:50],
        "held": len(m.items(space, status="quarantined", limit=1000)), "calls": len(gate.waiting(m, space)),
        "unconfirmed": {"count": len(others), "newest": [_short(i) for i in others[:20]]},
        "apps": sum(not a["removed"] for a in connected),
        "last_app": max((a["last"] or "" for a in connected), default="") or None,
        "backup": iso(copies[-1]) if copies else None, "locked": m.locked,
    }
