"""Assistants that may use the memory, each with its own key, what it may see, and a list of what it did.

A new app sees no private topic until the owner allows it. What a memory is about is judged by the small model, or by word lists
without it, so a topic is a strong filter and not a proof: what must never reach an assistant should not be stored at all.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from dataclasses import asdict, dataclass
from typing import Any

from . import gate
from .context import build
from .ledger import canonical
from .memory import Item, Memory, NotFound
from .text import is_relative, normalise, sentences, words
from .timeparse import iso
from .trust import Origin
from .upcoming import as_dicts, coming

PRIVATE = ("health", "money", "family", "address", "codes")
_SURE = 0.1  # share from ``area_of``; low, because showing too much is worse than hiding too much
_SECRET = re.compile(r"\d|passw|\bpin\b|passcode|secret|cvv|\botp\b|पासवर्ड|पिन|கடவுச்சொல்|ரகசிய", re.I)
_CODE_WORDS = re.compile(
    r"passw|\bpin\b|passcode|secret|cvv|\botp\b|aadhaar|passport n|social security|licen[cs]e n|"
    r"पासवर्ड|पिन|கடவுச்சொல்|ரகசிய|\d{4}[ -]\d{4}[ -]\d{4}",
    re.I,
)
# A fact with one of these names is about the topic, however it was said.
_SLOTS = {
    "home": "address",
    "address": "address",
    "allergy": "health",
    "diet": "health",
    "blood group": "health",
    "phone": "codes",
}
KEEP = 1000  # entries in the list of what one app did


@dataclass(frozen=True)
class App:
    id: str
    space: str
    name: str
    sees: tuple[str, ...]  # the private topics it may see
    writes: bool
    paused: bool
    created: float


def _seal(m: Memory, row: tuple[Any, ...]) -> str:
    return m.ledger.mac("app", canonical(list(row)))


def _load(m: Memory, where: str, args: tuple[Any, ...]) -> list[tuple[App, str]]:
    """Rows as the owner left them. A row that was changed outside this program opens nothing."""
    out = []
    with m._lock:
        rows = m.db.execute(
            "SELECT id,space,name,secret,sees,writes,paused,created,seal FROM apps WHERE " + where, args
        ).fetchall()
    for *row, seal in rows:
        if hmac.compare_digest(seal, _seal(m, tuple(row))):
            i, space, name, secret, sees, writes, paused, created = row
            out.append((App(i, space, name, tuple(json.loads(sees)), bool(writes), bool(paused), created), secret))
    return out


def _save(m: Memory, a: App, secret: str) -> None:
    row = (a.id, a.space, a.name, secret, json.dumps(sorted(a.sees)), int(a.writes), int(a.paused), a.created)
    with m._tx():
        m.db.execute("INSERT OR REPLACE INTO apps VALUES(?,?,?,?,?,?,?,?,?)", (*row, _seal(m, row)))


def _topics(sees: Any) -> tuple[str, ...]:
    if not isinstance(sees, (list, tuple)) or not all(s in PRIVATE for s in sees):
        raise ValueError(f"topics must be a list of {', '.join(PRIVATE)}")
    return tuple(sorted(set(sees)))


def add(m: Memory, space: str, name: str, *, sees: Any = (), writes: bool = True) -> tuple[App, str]:
    """A new app and its key. The key is shown once; only its fingerprint is kept."""
    name = " ".join(name.split())
    if not 1 <= len(name) <= 60:
        raise ValueError("give the app a name of up to 60 letters")
    if any(a.name.lower() == name.lower() for a, _ in _load(m, "space=?", (space,))):
        raise ValueError(f"there is already an app called {name}")
    key = "sm-" + secrets.token_urlsafe(24)
    app = App("a_" + secrets.token_hex(8), space, name, _topics(sees), writes, False, m.clock())
    _save(m, app, hashlib.sha256(key.encode()).hexdigest())
    return app, key


def by_key(m: Memory, key: str) -> App | None:
    found = _load(m, "secret=?", (hashlib.sha256(key.encode()).hexdigest(),)) if key.startswith("sm-") else []
    return found[0][0] if found else None


def by_name(m: Memory, space: str, name: str) -> App:
    for a, _ in _load(m, "space=?", (space,)):
        if a.name.lower() == name.lower() or a.id == name:
            return a
    raise ValueError(f"there is no app called {name}; add it first")


def change(
    m: Memory, space: str, app_id: str, *, sees: Any = None, writes: bool | None = None, paused: bool | None = None
) -> App:
    found = _load(m, "space=? AND id=?", (space, app_id))
    if not found:
        raise NotFound(app_id)
    old, secret = found[0]
    new = App(
        old.id,
        space,
        old.name,
        old.sees if sees is None else _topics(sees),
        old.writes if writes is None else writes,
        old.paused if paused is None else paused,
        old.created,
    )
    _save(m, new, secret)
    return new


def remove(m: Memory, space: str, app_id: str) -> None:
    with m._tx():
        if not m.db.execute("DELETE FROM apps WHERE space=? AND id=?", (space, app_id)).rowcount:
            raise NotFound(app_id)
        m.db.execute("DELETE FROM visits WHERE app=?", (app_id,))


def listed(m: Memory, space: str) -> list[dict[str, Any]]:
    out = []
    for a, _ in sorted(_load(m, "space=?", (space,)), key=lambda x: x[0].created):
        with m._lock:
            last = m.db.execute("SELECT max(at) FROM visits WHERE app=?", (a.id,)).fetchone()[0]
        out.append({**asdict(a), "created": iso(a.created), "last": iso(last)})
    return out


def visits(m: Memory, space: str, app_id: str, limit: int = 50) -> list[dict[str, Any]]:
    """What an app did, newest first. The list holds numbers of memories only, so an erased text is not in it."""
    if not _load(m, "space=? AND id=?", (space, app_id)):
        raise NotFound(app_id)
    with m._lock:
        rows = m.db.execute("SELECT at, what, ids FROM visits WHERE app=? ORDER BY seq DESC LIMIT ?", (app_id, limit)).fetchall()
    out = []
    for at, what, ids in rows:
        texts = []
        for i in json.loads(ids):
            try:
                texts.append(m.get(space, i).text)
            except NotFound:
                texts.append("")  # erased since
        out.append({"at": iso(at), "what": what, "texts": texts})
    return out


def written(m: Memory, space: str, app_id: str) -> list[str]:
    """The memories an app stored that still exist."""
    with m._lock:
        rows = m.db.execute("SELECT ids FROM visits WHERE app=? AND what='wrote'", (app_id,)).fetchall()
        ids = dict.fromkeys(i for (r,) in rows for i in json.loads(r))
        return [i for i in ids if m._row(i)]


def _note(m: Memory, app: App, what: str, ids: list[str]) -> None:
    with m._tx():
        m.db.execute("INSERT INTO visits(app, at, what, ids) VALUES(?,?,?,?)", (app.id, m.clock(), what, json.dumps(ids[:50])))
        # What it wrote is kept in full, so that all of it can be taken back.
        m.db.execute("DELETE FROM visits WHERE app=? AND what<>'wrote' AND seq<=(SELECT max(seq) FROM visits)-?", (app.id, KEEP))


# ---- what a memory is about ----------------------------------------------------------------------


def _about(m: Memory, text: str) -> frozenset[str]:
    from .forgetting import _GROUPS

    plain = normalise(text)
    found = {"family"} if any(is_relative(w) for w in words(plain)) else set()
    if _CODE_WORDS.search(plain):
        found.add("codes")
    if m.mind:
        parts = sentences(plain) or [plain]
        seen = m.mind.vectors(parts)
        found |= {name for name in PRIVATE[:4] if any(share >= _SURE for share, _, _ in m.mind.area_of(name, parts, seen))}
        if any(_SECRET.search(p) and m.mind.judge("code", p).score >= 0.5 for p in parts):
            found.add("codes")
    else:
        found |= {name for name in PRIVATE[:4] if re.search(rf"\b(?:{_GROUPS[name]})\b", plain, re.I)}
        if re.search(r"\d{6,}", plain):
            found.add("codes")
    return frozenset(found)


def topics(m: Memory, item: Item) -> frozenset[str]:
    """The private topics of a memory, with those of the note it was read from and of the facts read from it."""
    if item.id not in m.topics:
        family = [item]
        for p in item.parents:
            try:
                family.append(m.get(item.space, p))
            except NotFound:
                continue
        family += [f for i in list(family) if i.kind != "fact" for f in m.read_from(item.space, i.id)]
        found: set[str] = set()
        for text in dict.fromkeys(i.text for i in family):
            found |= _about(m, text)
        found |= {_SLOTS[i.attribute] for i in family if i.attribute in _SLOTS}
        found |= {"family" for i in family if i.entity and is_relative(i.entity.split()[0])}
        m.topics[item.id] = frozenset(found)
    return m.topics[item.id]


def may_see(m: Memory, app: App, item: Item) -> bool:
    return topics(m, item) <= set(app.sees)


# ---- what an app can do --------------------------------------------------------------------------


class Refused(PermissionError):
    pass


def _open(m: Memory, app: App) -> App:
    """The app as it is now, so that pausing or removing it counts at once, also for a program that is still running."""
    now = _load(m, "id=?", (app.id,))
    if not now:
        raise Refused("the owner removed this app")
    if now[0][0].paused:
        raise Refused("the owner paused this app")
    return now[0][0]


def recall(m: Memory, app: App, query: str, k: int, purpose: str, session: str) -> dict[str, Any]:
    app = _open(m, app)
    found = m.recall(
        app.space, query, min(max(k, 1), 30), purpose=purpose, session=f"{app.id}:{session}", visible=lambda i: may_see(m, app, i)
    )
    _note(m, app, "read", [h.item.id for h in found.hits])
    return {"memories": build(found, private=set(app.sees) != set(PRIVATE))["data"]}


def facts(m: Memory, app: App) -> dict[str, Any]:
    app = _open(m, app)
    used: list[str] = []

    def visible(item: Item) -> bool:
        if ok := may_see(m, app, item):
            used.append(item.id)
        return ok

    out = m.profile(app.space, visible=visible)
    _note(m, app, "read", used)
    return out


def due(m: Memory, app: App, days: int, minutes: int = 0) -> list[dict[str, Any]]:
    app = _open(m, app)
    found = coming(m, app.space, days=days, minutes=minutes, visible=lambda i: may_see(m, app, i))
    _note(m, app, "read", [c.id for c in found])
    return as_dicts(found)


def remember(m: Memory, app: App, text: str, origin: str, source: str, session: str, based_on: list[str]) -> dict[str, Any]:
    """Store a text for an app. The answer never says that a memory is already there or disagrees, because that would tell."""
    app = _open(m, app)
    if not app.writes:
        raise Refused("the owner lets this app read only")
    said = Origin(origin)
    if said in (Origin.USER, Origin.IMPORT):
        raise Refused("an app cannot store text as the owner's own words")
    for i in based_on:
        if not may_see(m, app, m.get(app.space, i)):
            raise NotFound(i)
    r = m.remember(
        app.space,
        text,
        origin=said,
        source=app.name + (f": {source}" if source else ""),
        session=f"{app.id}:{session}",
        parents=based_on,
    )
    if r.id and r.status not in ("duplicate", "rejected"):
        _note(m, app, "wrote", [r.id])
    return {"status": {"quarantined": "waits for the owner", "rejected": "not stored"}.get(r.status, "stored")}


def check(m: Memory, app: App, tool: str, arguments: Any) -> dict[str, Any]:
    app = _open(m, app)
    verdict = gate.check(m, app.space, tool, arguments).to_dict()["verdict"]
    _note(m, app, "asked to act", [])
    return {"verdict": verdict}
