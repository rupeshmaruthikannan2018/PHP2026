"""Move one space to another device: every memory with its origin, trust, date and history.

A backup holds the memories in plain form. The page locks the file with a password before it is saved; nothing here
writes it anywhere. Origins and trust in a file are believed only if this device sealed it, or if the owner says that
they made it. Otherwise everything in it counts as imported. The file also names what was erased, by number only, so
that an older backup cannot bring it back.
"""

from __future__ import annotations

import hmac
import json
import re
from typing import Any

from .apps import PRIVATE, _labels, label
from .ledger import canonical
from .memory import _CHANGEABLE, KINDS, MAX_TEXT, Memory
from .timeparse import iso
from .trust import Origin

FORMAT = "second-memory-backup"
_STATUS = ("active", "quarantined", "contested", "superseded", "rejected", "rolled_back")
_WORDS = ("text", "source", "session", "speaker", "entity", "attribute", "value", "keys")


def make(m: Memory, space: str) -> dict[str, Any]:
    """Everything in a space, oldest first. Erased memories are not in it, not even as a number."""
    with m._view():
        state = m._replay(m._tag(space), m.ledger.head()["seq"])
        bodies = dict(m.db.execute("SELECT p.id, p.body FROM payload p JOIN items i ON i.id=p.id WHERE i.space=?", (space,)))
        timers = dict(m.db.execute("SELECT id, until FROM timers"))
        labels = {i: said[i] for (i,) in m.db.execute("SELECT id FROM labels").fetchall() if (said := _labels(m, [i]))}
        rows = []
        for e in m.ledger.events(m._tag(space)):
            if e.type == "write" and e.body["id"] in state and e.body["id"] in bodies:
                said = json.loads(bodies[e.body["id"]])
                rows.append({**{n: e.body[n] for n in ("id", "kind", "origin", "valid_from", "parents", "reasons")},
                             **state[e.body["id"]], **{n: said[n] for n in (*_WORDS, "multi", "taught") if n in said},
                             **({"until": timers[e.body["id"]]} if e.body["id"] in timers else {}),
                             **({"private": sorted(labels[e.body["id"]])} if e.body["id"] in labels else {})})
        data = {"format": FORMAT, "version": 1, "made": iso(m.clock()), "memories": rows,
                "erased": sorted(_gone(m, space) - {r["id"] for r in rows})}
    with m._tx():
        m.note_copy(space)
    return {**data, "seal": _seal(m, data)}


def _gone(m: Memory, space: str) -> set[str]:
    return {x for e in m.ledger.events(m._tag(space)) if e.type == "erase" for x in e.body["ids"]}


def _even(value: Any) -> Any:
    """A browser writes 1750000000.0 as 1750000000, so numbers are compared by what they are."""
    if isinstance(value, dict):
        return {k: _even(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_even(v) for v in value]
    return repr(float(value)) if isinstance(value, int | float) else value


def _seal(m: Memory, data: dict[str, Any]) -> str:
    return m.ledger.mac("backup", canonical(_even({k: v for k, v in data.items() if k != "seal"})))


def _lessons(given: Any) -> bool:
    names = {"sentence", "who", "what", "value"}
    return isinstance(given, list) and len(given) <= 200 and all(
        isinstance(t, dict) and t.keys() == names and all(isinstance(v, str) and len(v) <= MAX_TEXT for v in t.values())
        for t in given)


def _checked(row: Any, n: int) -> dict[str, Any]:
    """A backup may come from anywhere, so every field is looked at before the first one is stored."""
    number = (int, float)
    if not (isinstance(row, dict) and isinstance(row.get("id"), str) and re.fullmatch(r"m_[0-9a-f]{16}", row["id"])
            and row.get("kind") in KINDS
            and row.get("status") in _STATUS and row.get("origin") in [o.value for o in Origin]
            and isinstance(row.get("text"), str) and 0 < len(row["text"]) <= MAX_TEXT
            and all(isinstance(row.get(w, ""), str) for w in _WORDS)
            and isinstance(row.get("trust"), number) and 0 <= row["trust"] <= 1
            and isinstance(row.get("valid_from"), number) and abs(row["valid_from"]) < 1e11
            and (row.get("until") is None or isinstance(row["until"], number) and abs(row["until"]) < 1e11)
            and _lessons(row.get("taught", []))
            and (row.get("private") is None or isinstance(row["private"], list) and set(map(str, row["private"])) <= set(PRIVATE))
            and (row.get("valid_to") is None or isinstance(row["valid_to"], number) and abs(row["valid_to"]) < 1e11)
            and isinstance(row.get("superseded_by"), str | None) and isinstance(row.get("pinned"), bool | int)
            and all(isinstance(row.get(w), list) and all(isinstance(x, str) for x in row[w]) for w in ("parents", "reasons"))):
        raise ValueError(f"entry {n} of this backup is damaged")
    # A browser writes 1750000000.0 as 1750000000, and the ledger tells the two apart.
    return {**row, "valid_from": float(row["valid_from"]),
            "valid_to": None if row.get("valid_to") is None else float(row["valid_to"])}


def _distrusted(m: Memory, space: str, row: dict[str, Any]) -> dict[str, Any]:
    """A row of a file that nobody stands behind: it says where it came from, but that is only a claim."""
    origin = Origin.IMPORT if row["origin"] == Origin.USER else Origin(row["origin"])
    trust = min(float(row["trust"]), m.policy.ceiling(origin))
    row = {**row, "origin": origin.value, "trust": trust, "pinned": False, "taught": [], "private": None}
    if row["status"] == "active" and (row["kind"] == "procedure" or m._judge(space, row["text"], origin, "", [])[2]):
        row["status"] = "quarantined"
    return row


def restore(m: Memory, space: str, data: Any, *, mine: bool = False) -> dict[str, Any]:
    """Add what a backup holds. What is here already stays, and what was erased here stays erased.

    ``mine`` is the owner's word that they made this file. A file sealed on this device does not need it.
    """
    if not isinstance(data, dict) or data.get("format") != FORMAT or not isinstance(data.get("memories"), list):
        raise ValueError("this file is not a backup of Second Memory")
    if data.get("version") != 1:
        raise ValueError("this backup was made by a newer version")
    rows = [_checked(r, n) for n, r in enumerate(data["memories"], 1)]
    named = data.get("erased", [])
    if not isinstance(named, list) or not all(isinstance(i, str) and re.fullmatch(r"m_[0-9a-f]{16}", i) for i in named):
        raise ValueError("this backup is damaged")
    believed = mine or isinstance(data.get("seal"), str) and hmac.compare_digest(_seal(m, data).encode(), data["seal"].encode())
    if not believed:
        rows = [_distrusted(m, space, r) for r in rows]
    added = known = erased = 0
    with m._tx():
        gone = _gone(m, space)
        here = {i.id for i in m.items(space, limit=10**9)}
        # Only the owner's own file may say what was erased elsewhere. What still stands here is reported, not erased.
        told = set(named) - gone - here if believed else set()
        told = {i for i in told if not m.db.execute("SELECT 1 FROM payload WHERE id=?", (i,)).fetchone()}
        if told:
            m._emit("erase", space, {"ids": sorted(told)})
            gone |= told
        taken = {r[0]: r[1] for r in m.db.execute(
            "SELECT slot, id FROM items WHERE space=? AND kind='fact' AND status='active' AND multi=0", (space,))}
        same = {(i.origin, i.valid_from, i.text) for i in m.items(space, limit=10**9) if i.kind != "fact"}
        new_ids: dict[str, str] = {}
        later: dict[str, str | None] = {}
        for row in rows:
            if row["id"] in gone or any(p in gone for p in row["parents"]):
                erased += 1
                continue
            if row["id"] in here or row["kind"] != "fact" and (row["origin"], row["valid_from"], row["text"]) in same:
                known += 1
                continue
            if any(p not in new_ids and p not in here for p in row["parents"]):
                known += 1  # built from a memory that was already here under another number
                continue
            state = {k: row[k] for k in _CHANGEABLE}
            slot = f"{row.get('entity', '')}\x1f{row.get('attribute', '')}"
            if row["kind"] == "fact" and row["status"] == "active" and not row.get("multi"):
                if slot in taken:  # the device in use has its own current value
                    state.update(status="superseded", valid_to=max(row["valid_from"], m.clock()), superseded_by=taken[slot])
                else:
                    taken[slot] = row["id"]
            # A changed file cannot claim more trust than this origin, or the owner's own yes, could have given.
            trust = min(float(row["trust"]), max(m.policy.ceiling(Origin(row["origin"])), m.policy.approved_trust))
            said = {w: row[w] for w in _WORDS if row.get(w)} | ({"multi": True} if row.get("multi") else {})
            said |= {"taught": row["taught"]} if row.get("taught") and row["origin"] == "user" else {}
            # The number is kept, so a memory erased here later cannot come back from the same file.
            free = not m.db.execute("SELECT 1 FROM payload WHERE id=?", (row["id"],)).fetchone()
            new_ids[row["id"]] = m._write(
                space, row["kind"], Origin(row["origin"]), trust, state["status"], row["valid_from"],
                [new_ids.get(p, p) for p in row["parents"]], row["reasons"], said, bool(row["pinned"]), state["valid_to"],
                item_id=row["id"] if free else "")
            if row.get("until") is not None:
                m._emit("timer", space, {"id": new_ids[row["id"]], "until": float(row["until"])})
            if row.get("private") is not None:
                label(m, space, new_ids[row["id"]], row["private"])
            later[new_ids[row["id"]]] = state["superseded_by"]
            if m.policy.untrusted(row["trust"]) and row.get("session"):
                m._expose(space, row["session"], row["trust"])
            added += 1
        for new_id, by in later.items():  # the replacement may come later in the file
            by = new_ids.get(by or "", by)
            if by and (by in here or by in later):
                m._set(space, new_id, "restored", superseded_by=by)
    return {"added": added, "known": known, "erased": erased, "believed": believed, "made": str(data.get("made", ""))[:40],
            "erased_elsewhere": sorted(set(named) & here) if believed else []}
