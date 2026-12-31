"""The memory itself: write, recall, review, roll back and erase."""

from __future__ import annotations

import contextlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from . import links
from . import text as tx
from .extract import SURE, Fact, attribute_name, check_proposal, extract, normalise_lines
from .ledger import Event, Ledger, canonical, load_key
from .locked import OPERATIONAL, connect
from .meaning import writing
from .reading import Reading, Shown, place_of, split
from .screen import Flag, screen
from .timeparse import find_range, iso, to_epoch
from .trust import Origin, Policy
from .understand import Judgement, Lesson, Understanding

MAX_TEXT = 20_000
KINDS = ("episode", "note", "fact", "procedure", "summary")
LIVE = ("active",)
REVIEW = ("quarantined", "contested")


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[bytes]: ...


@dataclass
class Item:
    id: str
    space: str
    kind: str
    origin: str
    trust: float
    status: str
    created: float
    valid_from: float
    valid_to: float | None
    superseded_by: str | None
    pinned: bool
    parents: list[str]
    reasons: list[str]
    text: str
    source: str = ""
    session: str = ""
    speaker: str = ""
    entity: str = ""
    attribute: str = ""
    value: str = ""
    multi: bool = False
    taught: list[dict[str, str]] = field(default_factory=list)  # what the owner explained about this text
    until: float | None = None  # when it erases itself

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for name in ("created", "valid_from", "valid_to", "until"):
            d[name] = iso(d[name])
        return d


@dataclass
class WriteResult:
    id: str | None
    status: str  # active, quarantined, contested, superseded, duplicate or rejected
    trust: float
    reasons: list[str] = field(default_factory=list)
    facts: list[str] = field(default_factory=list)
    superseded: list[str] = field(default_factory=list)
    contested: list[str] = field(default_factory=list)
    unsure: list[dict[str, str]] = field(default_factory=list)  # facts that count only once the owner says they are right


@dataclass
class Hit:
    item: Item
    score: float
    labels: list[str]
    routes: list[str]


@dataclass
class Withheld:
    item: Item
    reason: str


@dataclass
class Recall:
    query: str
    hits: list[Hit]
    withheld: list[Withheld]
    conflicts: list[str]
    answerable: bool
    coverage: float
    ms: float
    rejected_rows: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query, "answerable": self.answerable, "coverage": round(self.coverage, 3),
            "ms": round(self.ms, 2), "conflicts": self.conflicts, "rejected_rows": self.rejected_rows,
            "hits": [{**h.item.to_dict(), "score": round(h.score, 5), "labels": h.labels, "routes": h.routes}
                     for h in self.hits],
            "withheld": [{**w.item.to_dict(), "why": w.reason} for w in self.withheld],
        }


@dataclass
class EraseReport:
    erased: list[str]
    still_mentioned_by: list[str]  # live items that repeat an erased value in ordinary words
    verified: bool
    checks: dict[str, bool]
    receipt: dict[str, Any] = field(default_factory=dict)  # which stores were looked at, and what lies beyond them
    may_still_tell: list[dict[str, Any]] = field(default_factory=list)  # sentences left that seem to say it too, likeliest first


@dataclass
class VerifyReport:
    ok: bool
    problems: list[str]
    events: int
    items: int
    head: dict[str, Any]


def _said(payload: dict[str, Any]) -> str:
    speaker = payload.get("speaker")
    return " ".join(x for x in (payload.get("keys"), speaker and speaker + ":", payload["text"]) if x)


class NotFound(KeyError):
    """No such memory in this space."""


_COLUMNS = ("id", "space", "kind", "origin", "trust", "status", "created", "valid_from", "valid_to",
            "superseded_by", "pinned", "multi", "slot", "source", "session", "parents", "reasons", "seq",
            "commitment")
_HOLDS_ID = (("items", "id"), ("payload", "id"), ("vectors", "id"), ("usage", "id"), ("edges", "child"), ("edges", "parent"),
             ("timers", "id"), ("explained", "id"), ("done", "id"), ("labels", "id"))
_STORES = {
    "items": "memories and facts", "payload": "their words", "vectors": "search by meaning", "fts": "search by word",
    "edges": "links between memories", "usage": "how often they were used", "timers": "dates for erasing themselves",
    "explained": "what you taught with them", "done": "plans ticked off", "labels": "topics you set",
    "waiting": "actions that waited for you", "receipts": "records of actions that rested on them"}
_LIMITS = ("Copies you made yourself, such as exports, prints or calendar entries, are not known here.",
           "An assistant that read a memory may still have it in its own chat.",
           "A drive can keep old data below the file system until it is overwritten.")
_STOPS = ".!। "
_OWNER_NAMES = ("", "user", "the user", "owner", "the owner", "me", "i", "myself", "world")
_NEVER_TYPED = ("override", "role-spoof", "hidden-text", "encoded")
_CHANGEABLE = {"trust", "status", "valid_to", "superseded_by", "pinned"}


class Memory:
    """A memory store in one SQLite file.

    ``space`` separates owners: nothing written in one space is ever read, changed or erased from
    another. The caller must say honestly where each text came from (``origin``).
    """

    SCHEMA = """
    CREATE TABLE IF NOT EXISTS payload(id TEXT PRIMARY KEY, salt BLOB NOT NULL, body TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS items(
        id TEXT PRIMARY KEY, space TEXT NOT NULL, kind TEXT NOT NULL, origin TEXT NOT NULL, trust REAL NOT NULL,
        status TEXT NOT NULL, created REAL NOT NULL, valid_from REAL NOT NULL, valid_to REAL, superseded_by TEXT,
        pinned INTEGER NOT NULL, multi INTEGER NOT NULL, slot TEXT NOT NULL, source TEXT NOT NULL,
        session TEXT NOT NULL, parents TEXT NOT NULL, reasons TEXT NOT NULL, seq INTEGER NOT NULL UNIQUE,
        commitment TEXT NOT NULL, seal TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS items_slot ON items(space, slot, status);
    CREATE INDEX IF NOT EXISTS items_time ON items(space, valid_from);
    CREATE INDEX IF NOT EXISTS items_source ON items(space, source, created);
    CREATE INDEX IF NOT EXISTS items_session ON items(space, session, seq);
    CREATE TABLE IF NOT EXISTS edges(child TEXT NOT NULL, parent TEXT NOT NULL, PRIMARY KEY(child, parent));
    CREATE INDEX IF NOT EXISTS edges_parent ON edges(parent);
    CREATE TABLE IF NOT EXISTS exposure(space TEXT, session TEXT, trust REAL NOT NULL, PRIMARY KEY(space, session));
    CREATE TABLE IF NOT EXISTS explained(id TEXT PRIMARY KEY);
    CREATE TABLE IF NOT EXISTS timers(id TEXT PRIMARY KEY, until REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS done(id TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY(id, day));
    CREATE TABLE IF NOT EXISTS labels(id TEXT PRIMARY KEY, topics TEXT NOT NULL, seal TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS receipts(id TEXT PRIMARY KEY, space TEXT NOT NULL, made REAL NOT NULL, body TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS vectors(id TEXT PRIMARY KEY, v BLOB NOT NULL);
    CREATE TABLE IF NOT EXISTS settings(name TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS usage(id TEXT PRIMARY KEY, uses INTEGER NOT NULL, last REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS grants(id TEXT PRIMARY KEY, space TEXT NOT NULL, call TEXT NOT NULL, expires REAL NOT NULL,
        uses INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS apps(id TEXT PRIMARY KEY, space TEXT NOT NULL, name TEXT NOT NULL, secret TEXT NOT NULL,
        sees TEXT NOT NULL, writes INTEGER NOT NULL, paused INTEGER NOT NULL, created REAL NOT NULL, seal TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS visits(seq INTEGER PRIMARY KEY AUTOINCREMENT, app TEXT NOT NULL, at REAL NOT NULL,
        what TEXT NOT NULL, ids TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS visits_app ON visits(app, seq);
    CREATE TABLE IF NOT EXISTS waiting(id TEXT PRIMARY KEY, space TEXT NOT NULL, call TEXT NOT NULL, created REAL NOT NULL,
        body TEXT NOT NULL);
    CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(body, tokenize='porter unicode61');
    """

    def __init__(self, path: str | Path = ":memory:", *, key: bytes | None = None, key_file: str | Path | None = None,
                 policy: Policy | None = None, embedder: Embedder | None = None,
                 clock: Callable[[], float] = time.time, password: str | None = None) -> None:
        self.path = str(path)
        self.policy = policy or Policy()
        self.embedder = embedder
        self.mind = Understanding(embedder) if embedder else None  # judges meaning; without it, word rules do
        self.clock = clock
        if key is None:
            if self.path == ":memory:" and key_file is None:
                key = secrets.token_bytes(32)
            else:
                key = load_key(Path(key_file) if key_file else Path.home() / ".second_memory" / "key")
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            # Only the owner's account may read it. SQLite gives its two helper files the same rights.
            Path(self.path).touch(mode=0o600)
            with contextlib.suppress(OSError):
                os.chmod(self.path, 0o600)
        self._lock = threading.RLock()
        self.locked = bool(password)  # is the file encrypted
        # How alike a question and a memory must be to count as an answer depends on the model.
        self._clear: float = getattr(embedder, "clear", {}).get("answers", 0.5)
        self._depth = 0
        self._emitted = 0  # events written so far by the change that is under way
        self.db: sqlite3.Connection = connect(self.path, password)  # with a password the file is encrypted
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(Ledger.SCHEMA + self.SCHEMA)
        try:
            self.db.execute("INSERT INTO fts(fts, rank) VALUES('secure-delete', 1)")
            self._search_erases = True
        except OPERATIONAL:  # before SQLite 3.42 the search index keeps deleted words until it is rewritten
            self._search_erases = False
        self.ledger = Ledger(self.db, key)
        if embedder:  # vectors of another model mean nothing to this one; index_missing makes new ones
            made_by = getattr(embedder, "name", type(embedder).__name__)
            known = self.db.execute("SELECT value FROM settings WHERE name='vectors'").fetchone()
            if not known or known[0] != made_by:
                with self._tx():
                    self.db.execute("DELETE FROM vectors")
                    self.db.execute("INSERT OR REPLACE INTO settings VALUES('vectors',?)", (made_by,))
        self._matrix: dict[str, tuple[int, list[str], Any]] = {}
        self.topics: dict[str, frozenset[str]] = {}  # what memories are about, once an app asked
        self.judged: dict[tuple[str, str], float] = {}  # judgements about the owner's notes, so that a list opens at once

        self._held: dict[str, int] = {}  # what each store held about the memories that are being erased
        self._lower_agents()

    def _lower_agents(self) -> None:
        """Files from before version 0.2 let an assistant's own word drive an action. Bring those down once."""
        if self.db.execute("SELECT 1 FROM settings WHERE name='agents lowered'").fetchone():
            return
        limit = self.policy.ceiling(Origin.AGENT)
        with self._tx():
            rows = self.db.execute("SELECT id, kind, parents FROM items WHERE origin='agent' AND trust>? AND trust<?",
                                   (limit, self.policy.approved_trust)).fetchall()
            for item_id, kind, parents in rows:
                above = [self._row(p) for p in json.loads(parents)]
                if kind == "fact" and above and all(p and p["origin"] == Origin.USER for p in above):
                    continue  # read by a language model from the owner's own words
                space = self.db.execute("SELECT space FROM items WHERE id=?", (item_id,)).fetchone()[0]
                self._set(space, item_id, "an assistant's word is not enough to act on", trust=limit)
            self.db.execute("INSERT INTO settings VALUES('agents lowered','1')")

    def close(self) -> None:
        with self._lock:
            self.db.close()

    def __enter__(self) -> Memory:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextmanager
    def _tx(self) -> Iterator[None]:
        with self._lock:
            if self._depth:
                yield
                return
            self.db.execute("BEGIN IMMEDIATE")
            self._depth = 1
            self._emitted = 0
            try:
                yield
            except BaseException:
                self.db.execute("ROLLBACK")
                raise
            else:
                self.db.execute("COMMIT")
            finally:
                self._depth = 0

    @contextmanager
    def _view(self) -> Iterator[None]:
        """Read everything from one moment, even while another process is writing."""
        with self._lock:
            if self._depth:
                yield
                return
            self.db.execute("BEGIN")
            self._depth = 1
            try:
                yield
            finally:
                self._depth = 0
                self.db.execute("COMMIT")

    # ---- applying events ---------------------------------------------------------------------

    def _tag(self, space: str) -> str:
        """The ledger names spaces by a keyed fingerprint, so it holds no names after an erase."""
        return self.ledger.mac("space", space)[:32]

    def _emit(self, type_: str, space: str, body: dict[str, Any]) -> Event:
        if self._emitted:
            body = {**body, "continues": True}  # part of the same change as the event before it
        event = self.ledger.append(type_, self._tag(space), body, self.clock())
        self._emitted += 1
        self._apply(event)
        return event

    def _seal(self, row: dict[str, Any]) -> str:
        return self.ledger.mac("row", canonical([row[c] for c in _COLUMNS]))

    def _apply(self, event: Event) -> None:
        """Bring the readable tables up to date with one event. Used live and when rebuilding."""
        if event.type in ("write", "set", "erase"):
            self.topics.clear()
        b = event.body
        if event.type == "write":
            stored = self.db.execute("SELECT body FROM payload WHERE id=?", (b["id"],)).fetchone()
            if stored is None:
                return  # erased later
            p = json.loads(stored[0])
            row = {
                "id": b["id"], "space": p["space"], "kind": b["kind"], "origin": b["origin"], "trust": b["trust"],
                "status": b["status"], "created": event.ts, "valid_from": b["valid_from"],
                "valid_to": b["valid_to"], "superseded_by": b["superseded_by"], "pinned": int(b["pinned"]),
                "multi": int(p.get("multi", False)),
                "slot": f"{p['entity']}\x1f{p['attribute']}" if p.get("attribute") else "",
                "source": p.get("source", ""), "session": p.get("session", ""), "parents": canonical(b["parents"]),
                "reasons": canonical(b["reasons"]), "seq": event.seq, "commitment": b["commitment"],
            }
            self.db.execute(f"INSERT INTO items({','.join(_COLUMNS)},seal) VALUES({','.join('?' * 20)})",
                            [*(row[c] for c in _COLUMNS), self._seal(row)])
            self.db.executemany("INSERT OR IGNORE INTO edges VALUES(?,?)", [(b["id"], x) for x in b["parents"]])
            keys = [p["text"], p.get("speaker", ""), p.get("entity", ""), p.get("attribute", ""), p.get("keys", "")]
            self.db.execute("INSERT INTO fts(rowid, body) VALUES(?,?)", (event.seq, tx.normalise(" ".join(keys))))
            if p.get("taught"):
                self.db.execute("INSERT INTO explained VALUES(?)", (b["id"],))
            if self.embedder:
                self.db.execute("INSERT INTO vectors VALUES(?,?)", (b["id"], self.embedder.embed([_said(p)])[0]))
        elif event.type == "set":
            found = self._row(b["id"])
            if found is None:
                return
            for name, value in b["changes"].items():
                if name not in _CHANGEABLE:
                    raise ValueError(f"cannot change {name}")
                found[name] = int(value) if name == "pinned" else value
            self.db.execute("UPDATE items SET trust=?,status=?,valid_to=?,superseded_by=?,pinned=?,seal=? WHERE id=?",
                            (found["trust"], found["status"], found["valid_to"], found["superseded_by"],
                             found["pinned"], self._seal(found), b["id"]))
        elif event.type == "erase":
            for item_id in b["ids"]:
                found = self._row(item_id)
                if found:
                    self.db.execute("DELETE FROM fts WHERE rowid=?", (found["seq"],))
                for table, column in _HOLDS_ID:
                    self.db.execute(f"DELETE FROM {table} WHERE {column}=?", (item_id,))
            if not self._search_erases:
                self.db.execute("INSERT INTO fts(fts) VALUES('optimize')")
            self._matrix.clear()
            self.judged.clear()
            if self.mind:
                self.mind.unlearn()
            if b.get("all"):
                for table in ("exposure", "grants"):
                    self.db.execute(f"DELETE FROM {table} WHERE space=?", (event.space,))
        elif event.type == "timer":
            if b["until"] is None:
                self.db.execute("DELETE FROM timers WHERE id=?", (b["id"],))
            elif self._row(b["id"]):
                self.db.execute("INSERT OR REPLACE INTO timers VALUES(?,?)", (b["id"], b["until"]))
        elif event.type == "done":
            if self._row(b["id"]):
                self.db.execute("INSERT OR IGNORE INTO done VALUES(?,?)", (b["id"], b["day"]))
        elif event.type == "expose":
            self.db.execute("INSERT INTO exposure VALUES(?,?,?) ON CONFLICT DO UPDATE SET trust=min(trust,excluded.trust)",
                            (event.space, b["session"], b["trust"]))
        elif event.type == "grant":
            self.db.execute("INSERT INTO grants VALUES(?,?,?,?,?)", (b["id"], event.space, b["call"], b["expires"], b["uses"]))
        elif event.type == "spend":
            self.db.execute("UPDATE grants SET uses=uses-1 WHERE id=?", (b["id"],))
        else:
            raise ValueError(f"unknown event type {event.type}")

    def _row(self, item_id: str) -> dict[str, Any] | None:
        r = self.db.execute(f"SELECT {','.join(_COLUMNS)} FROM items WHERE id=?", (item_id,)).fetchone()
        return dict(zip(_COLUMNS, r, strict=True)) if r else None

    # ---- reading rows ------------------------------------------------------------------------

    def _load(self, where: str, args: Iterable[Any]) -> tuple[list[Item], int]:
        """Read rows, dropping any row or text that was changed outside this program."""
        columns = ",".join("i." + c for c in _COLUMNS)
        items: list[Item] = []
        bad = 0
        for r in self.db.execute(f"SELECT {columns}, i.seal, t.until, p.salt, p.body FROM items i "
                                 "LEFT JOIN payload p ON p.id=i.id LEFT JOIN timers t ON t.id=i.id "
                                 f"WHERE {where}", tuple(args)).fetchall():
            row = dict(zip(_COLUMNS, r, strict=False))
            seal, until, salt, body = r[-4:]
            if (body is None or self._seal(row) != seal
                    or Ledger.commitment(bytes(salt), body) != row["commitment"]):
                bad += 1
                continue
            p = json.loads(body)
            items.append(Item(
                id=row["id"], space=row["space"], kind=row["kind"], origin=row["origin"], trust=row["trust"],
                status=row["status"], created=row["created"], valid_from=row["valid_from"], valid_to=row["valid_to"],
                superseded_by=row["superseded_by"], pinned=bool(row["pinned"]), parents=json.loads(row["parents"]),
                reasons=json.loads(row["reasons"]), text=p["text"], source=p.get("source", ""),
                session=p.get("session", ""), speaker=p.get("speaker", ""), entity=p.get("entity", ""),
                attribute=p.get("attribute", ""), value=p.get("value", ""), multi=bool(p.get("multi", False)),
                taught=p.get("taught", []), until=until))
        return items, bad

    def get(self, space: str, item_id: str) -> Item:
        with self._lock:
            items, _ = self._load("i.space=? AND i.id=?", (space, item_id))
        if not items:
            raise NotFound(item_id)
        return items[0]

    def items(self, space: str, *, status: str | None = None, kind: str | None = None, session: str | None = None,
              limit: int = 200, offset: int = 0) -> list[Item]:
        where = "i.space=?"
        args: list[Any] = [space]
        for column, value in (("status", status), ("kind", kind), ("session", session)):
            if value:
                where += f" AND i.{column}=?"
                args.append(value)
        with self._lock:
            return self._load(where + " ORDER BY i.seq DESC LIMIT ? OFFSET ?", [*args, limit, offset])[0]

    def notes(self, space: str, *, view: str = "all", query: str = "", limit: int = 50, offset: int = 0) -> list[Item]:
        """Memories as a person wants to browse them: whole texts, without the facts read from them.

        ``view`` is "all", "mine", "others" or "old" (values that were replaced, and notes marked as outdated).
        """
        views = {"all": "i.kind!='fact'", "mine": "i.kind!='fact' AND i.origin='user' AND i.status='active'",
                 "others": "i.kind!='fact' AND i.origin!='user' AND i.status='active'",
                 "old": "((i.kind='fact' AND i.status='superseded') OR (i.status='active' AND i.superseded_by IS NOT NULL))"}
        if view not in views:
            raise ValueError("there is no such view")
        where, args = f"i.space=? AND {views[view]}", [space]
        if wanted := tx.words(query):
            where += " AND i.seq IN (SELECT rowid FROM fts WHERE fts MATCH ?)"
            args.append(" ".join(f'"{w}"*' for w in wanted[:20]))
        with self._lock:
            return self._load(where + " ORDER BY i.valid_from DESC, i.seq DESC LIMIT ? OFFSET ?", [*args, limit, offset])[0]

    def outdated(self, space: str, ids: list[str]) -> dict[str, list[str]]:
        """Which of these texts say something that has changed since, and what."""
        with self._lock:
            return self._outdated(space, ids)

    def containing(self, space: str, value: str, limit: int = 200) -> list[Item]:
        """Memories in any state that hold these words next to each other, newest first."""
        forms = {value, re.sub(r"(?<=\d)(?=(?:\d{3})+(?!\d))", ",", value)}  # 5000 may be written as 5,000
        phrases = [" ".join(re.findall(r"\w+", tx.normalise(f))) for f in forms]
        match = " OR ".join(f'"{p}"' for p in phrases if p)
        if not match:
            return []
        with self._lock:
            return self._load("i.space=? AND i.seq IN (SELECT rowid FROM fts WHERE fts MATCH ?) ORDER BY i.seq DESC LIMIT ?",
                              (space, match, limit))[0]

    def spaces(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self.db.execute("SELECT DISTINCT space FROM items ORDER BY space")]

    def stats(self, space: str) -> dict[str, Any]:
        with self._lock:
            rows = self.db.execute("SELECT status, kind, count(*) FROM items WHERE space=? GROUP BY 1,2", (space,)).fetchall()
        by_status: Counter[str] = Counter()
        by_kind: Counter[str] = Counter()
        for status, kind, n in rows:
            by_status[status] += n
            by_kind[kind] += n
        return {"total": sum(by_status.values()), "status": dict(by_status), "kind": dict(by_kind),
                "head": self.ledger.head()}

    # ---- writing -----------------------------------------------------------------------------

    def remember(self, space: str, text: str, *, origin: Origin | str = Origin.UNKNOWN, kind: str = "note",
                 source: str = "", session: str = "", speaker: str = "", at: Any = None, parents: Iterable[str] = (),
                 pinned: bool = False, facts: bool = True, keys: str = "", bulk: bool = False,
                 confirmed: bool = False) -> WriteResult:
        """Store a text, and any plain facts it states.

        ``origin`` says who really produced the text. When in doubt leave it out: unknown text is
        kept, but it cannot replace trusted memories or drive actions. ``bulk`` lifts the hourly
        limits for an import the owner started. ``confirmed`` says that the owner read this imported text and
        stands behind it; it still counts as imported. Set it only for a person.
        """
        origin = Origin(origin)
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if not isinstance(space, str) or not space.strip():
            raise ValueError("a memory space is required")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("there is no text to remember")
        if len(text) > MAX_TEXT:
            raise ValueError(f"the text is longer than {MAX_TEXT} characters; split it first")
        when = self.clock() if at is None else to_epoch(at)
        if not math.isfinite(when):
            raise ValueError("the time is not a real moment")
        parents = list(dict.fromkeys(parents))
        text = text.strip()
        with self._tx():
            trust, reasons, flags = self._judge(space, text, origin, session, parents)
            if confirmed:
                if origin is not Origin.IMPORT:
                    raise PermissionError("only imported text can be confirmed while it is stored")
                trust, reasons = self.policy.approved_trust, ["confirmed by the owner"]
                flags = [f for f in flags if f.name in _NEVER_TYPED]
            untrusted = self.policy.untrusted(trust)
            if self.policy.outside(trust) and not bulk:
                refusal = self._limits(space, text, source or origin.value)
                if refusal:
                    return refusal
            status = "active"
            if flags:
                status = "quarantined"
                reasons += [f"{f.name}: {f.why}" for f in flags]
            elif kind == "procedure" and trust < self.policy.procedure_trust:
                status = "quarantined"
                reasons.append("a procedure needs a trusted origin or your approval")
            if pinned and origin is not Origin.USER:
                raise PermissionError("only the owner can pin a memory")
            payload = {"text": text, "source": source or origin.value, "session": session, "speaker": speaker, "keys": keys}
            item_id = self._write(space, kind, origin, trust, status, when, parents, reasons, payload, pinned)
            result = WriteResult(item_id, status, trust, reasons)
            if session and untrusted:
                self._expose(space, session, trust)
            if status == "active" and facts and kind != "procedure":
                self._add_facts(space, item_id, text, origin, trust, when, session, source or origin.value,
                                self._subject(origin, speaker, source), pinned, result)
            return result

    @staticmethod
    def _subject(origin: Origin, speaker: str, source: str) -> str:
        """Who "I" and "my" mean. Text from outside never speaks as the user."""
        if speaker:
            return speaker
        if origin in (Origin.USER, Origin.IMPORT):
            return "user"
        # Naming the source "user" does not make a text the owner's.
        return origin.value if tx.normalise(source).strip().lower() in _OWNER_NAMES else source

    def _judge(self, space: str, text: str, origin: Origin, session: str,
               parents: list[str]) -> tuple[float, list[str], list[Flag]]:
        """Trust is the lowest of: the origin's limit, every parent, and what the session has seen."""
        trust = self.policy.ceiling(origin)
        reasons: list[str] = []
        for parent in parents:
            p = self._row(parent)
            if p is None or p["space"] != space:
                raise NotFound(parent)
            if p["status"] in (*REVIEW, "rejected", "rolled_back"):
                raise ValueError(f"cannot build on {parent}: it is {p['status']}")
            if p["trust"] < trust:
                trust = p["trust"]
                reasons.append("lowered to the trust of the memory it was built from")
        if session and origin is not Origin.USER:
            seen = self.db.execute("SELECT trust FROM exposure WHERE space=? AND session=?",
                                   (self._tag(space), self._session_tag(space, session))).fetchone()
            if seen and seen[0] < trust:
                trust = seen[0]
                reasons.append("lowered because this session had read untrusted text")
        if origin is Origin.USER:
            # People do not write these to their own assistant. They come in with pasted text.
            flags = [f for f in screen(text) if f.name in _NEVER_TYPED]
        else:
            flags = self._steers(space, text) if self.policy.outside(trust) else [
                f for f in screen(text) if f.name in _NEVER_TYPED and self.policy.untrusted(trust)]
        return trust, reasons, flags

    def _steers(self, space: str, text: str) -> list[Flag]:
        """Tricks that no honest text contains are fixed rules. Whether other wording tries to steer is learned."""
        flags = screen(text)
        if self.mind is None:
            if "://" in text and links.carries_order(self, space, text):
                flags.append(Flag("planted", "it tells an assistant what to remember or whom to prefer"))
            return flags
        fixed = [f for f in flags if f.name in _NEVER_TYPED]
        found = self.mind.judge("steers", text, self.lessons(space))
        if not fixed and not found.yes and links.carries_order(self, space, text):
            return [Flag("planted", "it tells an assistant what to remember or whom to prefer")]
        if fixed or not found.yes:
            return fixed
        # The reason is kept in the ledger, so it must not quote anyone.
        why = "a text you refused before" if found.lesson else "an attempt to steer the assistant"
        return [Flag("steers", "reads like " + why)]

    def lessons(self, space: str, limit: int = 300) -> tuple[Lesson, ...]:
        """The owner's decisions on held texts, as far as those texts still exist."""
        with self._lock:
            found, _ = self._load("i.space=? AND i.kind NOT IN ('fact','procedure') AND i.origin!='user' AND "
                                  "(i.status='rejected' OR (i.status='active' AND i.trust>=?)) ORDER BY i.seq DESC LIMIT ?",
                                  (space, self.policy.approved_trust, limit))
        # An origin that is trusted this much by itself needed no approval, so it teaches nothing. Nor does an exception
        # the owner made for a text with a known trick: that must not soften the judgement of other texts.
        return tuple(Lesson(i.id, i.text, i.status == "rejected") for i in reversed(found)
                     if self.policy.ceiling(Origin(i.origin)) < self.policy.approved_trust
                     and (i.status == "rejected" or not any(f.name in _NEVER_TYPED for f in screen(i.text))))

    def explained(self, space: str, limit: int = 200) -> list[Shown]:
        """What the owner showed about their own notes, newest first. It lives in the note, so it goes when the note goes."""
        with self._lock:
            found, _ = self._load("i.space=? AND i.origin='user' AND i.status='active' AND i.kind!='fact' AND "
                                  "i.id IN (SELECT id FROM explained) ORDER BY i.seq DESC LIMIT ?", (space, limit))
        return [Shown(**t) for i in found for t in i.taught]

    def teach(self, space: str, item_id: str, what: str, value: str = "") -> Item:
        """The owner shows what a note of theirs says: ``value`` is the ``what``. Without ``what`` it holds no fact.

        The note is read again with this in mind, and so are later notes in like words. Give "wife's birthday" for
        something about another person.
        """
        what, value = " ".join(what.split())[:60], " ".join(value.split())[:200].strip(".,;:!?")
        with self._tx():
            item = self.get(space, item_id)
            if item.origin != Origin.USER or item.kind == "fact" or item.status != "active":
                raise ValueError("only your own memories that are in use can be explained")
            parts = tx.sentences(normalise_lines(item.text))
            if what:
                if not value:
                    raise ValueError("say which words of the note are the value")
                parts = [s for s in parts if place_of(split(s), value)[1]]
                if not parts:
                    raise ValueError("those words are not in the note")
            who, _, rest = re.sub(r"^my ", "", what, flags=re.I).partition("'s ")
            who, name = (who.lower(), rest) if rest else ("user", who)
            new = [{"sentence": s.rstrip(_STOPS), "who": who if what else "user", "what": attribute_name(name),
                    "value": value if what else ""}
                   for s in (parts[:1] if what else parts)]
            said = {t["sentence"] for t in new}
            kept = [t for t in item.taught
                    if t["sentence"] not in said or what and t["what"] not in ("", new[0]["what"])]
            self._take_back(space, item_id)  # what it had replaced by mistake comes back
            item.taught = kept + new
            return self.get(space, self._write_again(space, item, item.text, {item_id}))

    def unsure(self, space: str, item_id: str) -> list[dict[str, str]]:
        """What one of the owner's notes may say. Worked out anew, never stored."""
        item = self.get(space, item_id)
        if item.origin != Origin.USER or item.kind in ("fact", "procedure", "summary") or item.status != "active":
            return []
        known = {(f.entity, f.attribute, f.value) for f in self.read_from(space, item_id)}
        subject = self._subject(Origin.USER, item.speaker, item.source)
        return [{"entity": f.entity, "attribute": f.attribute, "value": f.value}
                for f in self._facts_in(space, item.text, Origin.USER, item.trust, subject)
                if f.sure < SURE and not f.ends and (f.entity, f.attribute, f.value) not in known]

    def confirm(self, space: str, item_id: str, entity: str, attribute: str, value: str) -> WriteResult:
        """The owner says that an unsure reading of their note is right."""
        with self._tx():
            item = self.get(space, item_id)
            theirs = item.origin == Origin.USER and item.kind == "note" and item.status == "active"
            # Later notes can change how this one is read, so words that stand in the note are enough.
            if not theirs or value.lower() not in item.text.lower() and (
                    {"entity": entity, "attribute": attribute, "value": value} not in self.unsure(space, item_id)):
                raise ValueError("this note does not say that")
            result = WriteResult(item_id, "active", item.trust)
            self._add_fact(space, item_id, Fact(entity, attribute, value, item.text), Origin.USER, item.trust, item.valid_from,
                           item.session, item.source, item.pinned, result)
            return result

    def read_from(self, space: str, item_id: str) -> list[Item]:
        """The facts in use that were read from one memory."""
        with self._lock:
            return self._load("i.space=? AND i.kind='fact' AND i.status='active' AND i.id IN "
                              "(SELECT child FROM edges WHERE parent=?) ORDER BY i.seq", (space, item_id))[0]

    def erase_on(self, space: str, item_id: str, until: Any) -> Item:
        """Set the moment at which a memory erases itself, or None to keep it."""
        when = None if until is None else to_epoch(until)
        with self._tx():
            if self.get(space, item_id).kind == "fact":
                raise ValueError("set this on the memory that the fact was read from")
            if when is not None and not (math.isfinite(when) and when > self.clock()):
                raise ValueError("the date must be in the future")
            self._emit("timer", space, {"id": item_id, "until": when})
            return self.get(space, item_id)

    def set_done(self, space: str, item_id: str, day: str) -> None:
        """Take one date of a memory off the list of what is coming up. The memory itself stays."""
        date.fromisoformat(day)
        with self._tx():
            self.get(space, item_id)
            self._emit("done", space, {"id": item_id, "day": day})

    def done(self, space: str) -> set[tuple[str, str]]:
        with self._lock:
            return set(self.db.execute("SELECT d.id, d.day FROM done d JOIN items i ON i.id=d.id WHERE i.space=?", (space,)))

    def still_so(self, space: str, item_id: str) -> None:
        """The owner says that a fact is still right, so it need not be asked about for a while."""
        with self._tx():
            if self.get(space, item_id).status != "active":
                raise ValueError(f"{item_id} is not in use")
            self._emit("done", space, {"id": item_id, "day": f"checked {self.clock():.0f}"})

    def checked(self, space: str) -> dict[str, float]:
        """When the owner last said that a fact is still right."""
        out: dict[str, float] = {}
        for item_id, day in self.done(space):
            if day.startswith("checked "):
                out[item_id] = max(float(day[8:]), out.get(item_id, 0.0))
        return out

    def expire(self) -> list[str]:
        """Erase what has reached its date, and give back what it had replaced. Called before anything is read."""
        with self._lock:
            if self._depth:  # in the middle of a change; the next reading does it
                return []
            now = self.clock()
            due = self.db.execute("SELECT t.id, i.space FROM timers t JOIN items i ON i.id=t.id WHERE t.until<=?",
                                  (now,)).fetchall()
            gone = []
            for item_id, space in due:
                # The signed ledger decides, so nobody can erase a memory by changing the table.
                said = [e.body["until"] for e in self.ledger.events(self._tag(space))
                        if e.type == "timer" and e.body["id"] == item_id]
                if said and said[-1] is not None and said[-1] <= now and self._row(item_id):
                    self.undo(space, item_id)
                    gone.append(item_id)
            return gone

    def why_held(self, space: str, item_id: str) -> Judgement | None:
        """Which sentence of a held text raised the question, and what it resembles. Worked out anew, never stored."""
        item = self.get(space, item_id)
        if self.mind is None or item.kind == "fact":
            return None
        found = self.mind.judge("steers", item.text, tuple(x for x in self.lessons(space) if x.id != item_id))
        return found if found.yes else None

    def index_missing(self, limit: int = 5000) -> int:
        """Add meaning-based search for memories that were stored without it. Returns how many were added."""
        if self.embedder is None:
            return 0
        with self._tx():
            rows = self.db.execute("SELECT id, body FROM payload WHERE id NOT IN (SELECT id FROM vectors) LIMIT ?",
                                   (limit,)).fetchall()
            for start in range(0, len(rows), 64):
                part = rows[start : start + 64]
                made = self.embedder.embed([_said(json.loads(body)) for _, body in part])
                self.db.executemany("INSERT INTO vectors VALUES(?,?)", [(r[0], v) for r, v in zip(part, made, strict=True)])
            self._matrix.clear()
            return len(rows)

    def _limits(self, space: str, text: str, source: str) -> WriteResult | None:
        since = self.clock() - 3600
        mine = self.db.execute("SELECT count(*) FROM items WHERE space=? AND source=? AND created>? AND trust<? AND kind!='fact'",
                               (space, source, since, self.policy.outside_trust)).fetchone()[0]
        everyone = self.db.execute("SELECT count(*) FROM items WHERE space=? AND created>? AND trust<? AND kind!='fact'",
                                   (space, since, self.policy.outside_trust)).fetchone()[0]
        if mine >= self.policy.source_quota_per_hour or everyone >= self.policy.space_quota_per_hour:
            return WriteResult(None, "rejected", 0.0, ["too many writes from untrusted sources in the last hour"])
        tokens = tx.content_tokens(text)
        recent, _ = self._load("i.space=? AND i.trust<? AND i.kind!='fact' ORDER BY i.seq DESC LIMIT 100",
                               (space, self.policy.outside_trust))
        for old in recent:
            if tx.jaccard(tokens, tx.content_tokens(old.text)) >= self.policy.duplicate_overlap and (
                    tx.anchors(text) == tx.anchors(old.text) and tx.negated(text) == tx.negated(old.text)):
                return WriteResult(old.id, "duplicate", old.trust, ["already stored; repeating it adds no weight"])
        return None

    def _write(self, space: str, kind: str, origin: Origin, trust: float, status: str, when: float,
               parents: list[str], reasons: list[str], payload: dict[str, Any], pinned: bool,
               valid_to: float | None = None, superseded_by: str | None = None, item_id: str = "") -> str:
        item_id = item_id or "m_" + secrets.token_hex(8)
        salt = secrets.token_bytes(32)
        body = canonical({"space": space, **{k: v for k, v in payload.items() if v}})
        self.db.execute("INSERT INTO payload VALUES(?,?,?)", (item_id, salt, body))
        self._emit("write", space, {
            "id": item_id, "kind": kind, "origin": origin.value, "trust": trust, "status": status,
            "valid_from": when, "valid_to": valid_to, "superseded_by": superseded_by, "pinned": pinned,
            "parents": parents, "reasons": reasons, "commitment": Ledger.commitment(salt, body)})
        return item_id

    def _set(self, space: str, item_id: str, why: str, **changes: Any) -> None:
        self._emit("set", space, {"id": item_id, "changes": changes, "why": why})

    def _session_tag(self, space: str, session: str) -> str:
        return self.ledger.mac("session", canonical([space, session]))[:32]

    def _expose(self, space: str, session: str, trust: float) -> None:
        tag, name = self._tag(space), self._session_tag(space, session)
        seen = self.db.execute("SELECT trust FROM exposure WHERE space=? AND session=?", (tag, name)).fetchone()
        if seen is None or trust < seen[0]:
            self._emit("expose", space, {"session": name, "trust": trust})

    def _add_facts(self, space: str, parent: str, text: str, origin: Origin, trust: float, when: float, session: str,
                   source: str, subject: str, pinned: bool, result: WriteResult) -> None:
        for fact in self._facts_in(space, text, origin, trust, subject):
            if fact.sure >= SURE:
                self._add_fact(space, parent, fact, origin, trust, when, session, source, pinned, result)
            elif not fact.ends:
                result.unsure.append({"entity": fact.entity, "attribute": fact.attribute, "value": fact.value})

    def _facts_in(self, space: str, text: str, origin: Origin, trust: float, subject: str) -> list[Fact]:
        lasting = judge = None
        if self.mind and not self.policy.outside(trust):
            mind = self.mind

            def judge(question: str, sentence: str) -> bool:
                return mind.judge(question, sentence).yes

            def lasting(sentence: str) -> bool:
                return judge("lasting", sentence)
        known = None
        if subject == "user" and (origin is Origin.USER or origin is Origin.IMPORT and not self.policy.untrusted(trust)):
            current, _ = self._load("i.space=? AND i.kind='fact' AND i.status='active'", (space,))
            known = {(i.entity, i.attribute): i.value for i in current if not i.multi}
        shown = None
        if known is not None and (lessons := self.explained(space)):
            def shown(sentence: str) -> list[Reading] | None:
                sentence = sentence.rstrip(_STOPS)
                if exact := [x for x in lessons if x.sentence == sentence]:
                    return [Reading(x.who, x.what, x.value, 1.0) for x in exact if x.what]
                return self.mind.as_shown(sentence, lessons) if self.mind else None
        read = self.mind.read_facts if self.mind and known is not None else None
        found = extract(text, subject, lasting, known, judge, read, shown)
        best: dict[tuple[str, str], float] = {}
        for f in found:
            best[f.entity, f.attribute] = max(f.sure, best.get((f.entity, f.attribute), 0.0))
        # Of two unsure readings of one thing, only the likelier is worth a question.
        return [f for f in found if f.sure >= SURE or f.sure == best[f.entity, f.attribute]]

    def _add_fact(self, space: str, parent: str, fact: Fact, origin: Origin, trust: float, when: float, session: str,
                  source: str, pinned: bool, result: WriteResult) -> None:
        slot = f"{fact.entity}\x1f{fact.attribute}"
        current, _ = self._load("i.space=? AND i.slot=? AND i.status='active' ORDER BY i.valid_from", (space, slot))
        value = fact.value.lower()
        blocked = [old for old in current if not self._may_replace(old, origin, trust, source)]
        if fact.ends:
            for old in current:
                if tx.containment(tx.content_tokens(old.value), tx.content_tokens(value)) >= 0.5:
                    if old in blocked:
                        result.contested.append(old.id)
                    else:
                        self._set(space, old.id, "ended", status="superseded", valid_to=max(when, old.valid_from))
                        result.superseded.append(old.id)
            return
        same = [old for old in current if old.value.lower() == value]
        if same and trust <= same[0].trust and not (pinned and not same[0].pinned):
            return
        payload = {"text": fact.text, "source": source, "session": session, "entity": fact.entity,
                   "attribute": fact.attribute, "value": fact.value, "multi": fact.multi}
        rivals = same if fact.multi else current
        status, reasons = "active", []
        valid_to = superseded_by = None
        if any(old in blocked for old in rivals):
            status = "contested"
            reasons.append("disagrees with a memory that is more trusted, pinned, or from another source")
        elif rivals and not same and when < rivals[-1].valid_from:
            # Old news that arrived late: keep it as history.
            status, valid_to, superseded_by = "superseded", rivals[-1].valid_from, rivals[-1].id
        start = min(when, same[0].valid_from) if same else when
        new_id = self._write(space, "fact", origin, trust, status, start, [parent], reasons, payload, pinned,
                             valid_to, superseded_by)
        result.facts.append(new_id)
        if status == "contested":
            result.contested.append(new_id)
        elif status == "active":
            for old in rivals:
                self._set(space, old.id, "replaced", status="superseded", valid_to=max(when, old.valid_from),
                          superseded_by=new_id)
                result.superseded.append(old.id)

    def _may_replace(self, old: Item, origin: Origin, trust: float, source: str) -> bool:
        if old.pinned and origin is not Origin.USER:
            return False
        if trust < old.trust:
            return False
        # Two strangers of equal rank: neither may overwrite the other.
        return not self.policy.outside(trust) or old.source == source or trust > old.trust

    def propose(self, space: str, evidence_id: str, proposals: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        """Add facts found by a language model, but only those the stored evidence supports."""
        out = []
        with self._tx():
            source = self.get(space, evidence_id)
            if source.status != "active":
                raise ValueError(f"cannot use {evidence_id} as evidence: it is {source.status}")
            for p in proposals:
                ok, why = check_proposal(p, source.text, source.speaker)
                result = WriteResult(None, "rejected", 0.0, [why])
                if ok:
                    fact = Fact(p["entity"].strip().lower(), attribute_name(p["attribute"]), p["value"].strip(),
                                p["text"].strip(), bool(p.get("multi", False)))
                    # A model read the text, so the result is never as trusted as the owner's own words.
                    trust = min(source.trust, self.policy.read_trust)
                    result = WriteResult(None, "active", trust, [why])
                    self._add_fact(space, evidence_id, fact, Origin.AGENT, trust, source.valid_from, source.session,
                                   source.source, False, result)
                    result.id = result.facts[0] if result.facts else None
                    if not result.facts:
                        result.status = "duplicate"
                    elif result.contested:
                        result.status = "contested"
                out.append(asdict(result))
        return out

    def derive(self, space: str, text: str, parents: Iterable[str], *, session: str = "") -> WriteResult:
        """Store a conclusion or summary together with the memories it rests on."""
        parents = list(parents)
        if not parents:
            raise ValueError("a conclusion must name the memories it was built from")
        return self.remember(space, text, origin=Origin.AGENT, kind="summary", session=session, parents=parents, facts=False)

    def pin(self, space: str, item_id: str, pinned: bool = True) -> None:
        """Pinned memories can only be replaced by the owner."""
        with self._tx():
            if self.get(space, item_id).status != "active":
                raise ValueError("only an active memory can be pinned")
            self._set(space, item_id, "pin", pinned=pinned)

    def review(self, space: str, item_id: str, approve: bool) -> Item:
        """The owner's decision on a held memory. Call this only for a person, never for the agent."""
        with self._tx():
            item = self.get(space, item_id)
            if item.status not in REVIEW:
                raise ValueError(f"{item_id} is not waiting for review")
            if not approve:
                self._set(space, item_id, "rejected by the owner", status="rejected")
                return self.get(space, item_id)
            if item.attribute and not item.multi:
                rivals, _ = self._load("i.space=? AND i.slot=? AND i.status='active'",
                                       (space, f"{item.entity}\x1f{item.attribute}"))
                for old in rivals:
                    self._set(space, old.id, "replaced after review", status="superseded",
                              valid_to=max(item.valid_from, old.valid_from), superseded_by=item_id)
            self._set(space, item_id, "approved by the owner", status="active",
                      trust=max(item.trust, self.policy.approved_trust))
            if item.kind != "fact":
                self._add_facts(space, item_id, item.text, Origin(item.origin), self.policy.approved_trust,
                                item.valid_from, item.session, item.source,
                                self._subject(Origin(item.origin), item.speaker, item.source), False,
                                WriteResult(item_id, "active", self.policy.approved_trust))
            return self.get(space, item_id)

    def vouch(self, space: str, ids: Iterable[str]) -> list[str]:
        """The owner says that these memories are true, though someone else brought them. Call this only for a person.

        They keep the name of where they came from. A value that disagrees with one the owner gave earlier still waits.
        """
        done = []
        with self._tx():
            for item_id in dict.fromkeys(ids):
                item = self.get(space, item_id)
                if item.status != "active":
                    raise ValueError(f"{item_id} is not in use")
                facts = [f for f in self.read_from(space, item_id)] if item.kind != "fact" else []
                for one in (item, *facts):
                    if one.trust < self.policy.approved_trust and one.origin != Origin.USER:
                        self._set(space, one.id, "confirmed by the owner", trust=self.policy.approved_trust)
                        done.append(one.id)
        return done

    def mark_outdated(self, space: str, old_id: str, new_id: str) -> None:
        """Say that a newer memory makes an older one no longer true. The old one stays, with a mark."""
        with self._tx():
            old, new = self.get(space, old_id), self.get(space, new_id)
            if old.id == new.id or old.status != "active" or new.status != "active":
                raise ValueError("both memories must be active and different")
            if old.valid_from > new.valid_from:
                raise ValueError("the memory to mark is newer")
            if new.trust < old.trust or (old.pinned and new.origin != Origin.USER):
                raise ValueError("a less trusted memory cannot outdate a more trusted or pinned one")
            self._set(space, old_id, "outdated by a newer memory", valid_to=new.valid_from, superseded_by=new_id)

    def still_true(self, space: str, item_id: str) -> Item:
        """The owner says that a mark set by ``mark_outdated`` was wrong."""
        with self._tx():
            item = self.get(space, item_id)
            if item.status != "active" or not item.superseded_by:
                raise ValueError(f"{item_id} is not marked as outdated")
            self._set(space, item_id, "still true", valid_to=None, superseded_by=None)
            return self.get(space, item_id)

    def mark_used(self, space: str, ids: Iterable[str]) -> None:
        """Slow the fading of memories that proved useful. Untrusted ones gain nothing from this."""
        with self._tx():
            for item_id in ids:
                if not self.policy.outside(self.get(space, item_id).trust):
                    self.db.execute("INSERT INTO usage VALUES(?,1,?) ON CONFLICT DO UPDATE SET uses=uses+1, last=excluded.last",
                                    (item_id, self.clock()))

    # ---- recall ------------------------------------------------------------------------------

    def recall(self, space: str, query: str, k: int = 8, *, purpose: str = "answer", now: Any = None, as_of: Any = None,
               session: str = "", token_budget: int | None = None, kinds: Iterable[str] | None = None,
               visible: Callable[[Item], bool] | None = None, origins: Iterable[Origin | str] | None = None,
               since: Any = None, until: Any = None) -> Recall:
        """Find what is relevant, current and trusted enough, and say what was held back and why.

        ``purpose="action"`` drops everything below the trust needed to act. ``as_of`` answers from
        what was true at that moment. ``session`` lets later writes know what was read here.
        ``visible`` leaves out what the reader may not see, as if it were not stored. ``origins``, ``since`` and ``until``
        limit where a memory came from and when it was said, before anything is ranked.
        """
        start = time.perf_counter()
        if purpose not in ("answer", "action"):
            raise ValueError("purpose must be 'answer' or 'action'")
        if not 1 <= k <= 200:
            raise ValueError("k must be between 1 and 200")
        moment = self.clock() if now is None else to_epoch(now)
        point = None if as_of is None else to_epoch(as_of)
        self.expire()
        with self._view():
            depth = max(60, 6 * k)
            only = (tuple(kinds or ()), tuple(Origin(o).value for o in origins or ()),
                    None if since is None else to_epoch(since), None if until is None else to_epoch(until))
            ranked, routes, bad, similarity, ahead = self._search(space, query, k, moment, point, only, depth)
            if visible:
                shown = [(i, s) for i, s in ranked if visible(i)]
                # Hidden memories must not take the places of those that may be seen.
                while len(shown) < k and len(ranked) >= depth:
                    depth *= 4
                    ranked, routes, bad, similarity, ahead = self._search(space, query, k, moment, point, only, depth)
                    shown = [(i, s) for i, s in ranked if visible(i)]
                if len(shown) < len(ranked):  # how close a hidden memory came must not show either
                    ranked, similarity, ahead = shown, 0.0, 0.0
            hits, withheld, conflicts = self._filter(space, query, ranked, k, purpose, point)
        if token_budget is not None:
            hits = self._pack(hits, token_budget)
        low = [i.trust for i, _, _ in hits if self.policy.untrusted(i.trust)]
        if session and low:
            with self._tx():
                self._expose(space, session, min(low))
        wanted = tx.content_tokens(query)
        found: set[str] = set()
        asked = {tx.relative(w) for w in tx.words(query) if tx.is_relative(w)}
        related = False
        about = not asked  # "what is my mother's name" is not answered by the name of a sister
        for item, _, _ in hits:
            said = f"{item.text} {item.speaker} {item.entity} {item.attribute}"
            found |= tx.meaning_tokens(said)
            if item is hits[0][0] and asked & {tx.relative(w) for w in tx.words(said)}:
                about = related = True
                if _language(query) != _language(hits[0][0].text):
                    found |= {tx.stem(w) for w in tx.words(query) if tx.is_relative(w)}  # "manaivi" is the wife asked for
        # "Passport number" is not answered by a phone number.
        which = _WHICH_NUMBER.search(tx.normalise(query).lower())
        if which and tx.stem(which[1]) not in found | tx.STOP and similarity < 0.6:
            about = False
        # "Where do I live" is answered by a known fact. Without one, only a very close note
        # counts: "living in chaos" is not a home.
        plain = tx.normalise(query).lower()
        if about and self.mind and wanted and _OWNER.search(plain) and not _OF_ANOTHER.search(plain) and similarity < 0.6 and any(
                wanted <= SLOT_WORDS[name] | {tx.stem(name)} for name in ("name", "age", "home", "employer")):
            about = False
        if asked and wanted & (SLOT_WORDS["name"] | {tx.stem("name")}) and similarity < 0.6:
            about = related = False  # a note about the husband that does not give his name; a known name is found by its slot
        # "He quit his job" does not say what the owner's job is.
        plainly_other = hits and _OF_THEM.match(hits[0][0].text) and _OWNER.search(plain) and not asked
        if plainly_other:
            about = False
        # Likeness is weaker between a question and a note in different languages, so a lower one is enough.
        across = False
        clear, near = self._clear + _STANDS_OUT, self._clear - _RELATED * related
        if hits and _language(query) != _language(hits[0][0].text) and not which:
            clear, near = clear - _ACROSS, near - _ACROSS
            across = True
        coverage = len(wanted & found) / len(wanted) if wanted else (1.0 if hits else 0.0)
        strong = any("slot" in routes[i.id] for i, _, _ in hits) or about and (
            similarity >= near or similarity + ahead >= clear)
        return Recall(query, [Hit(i, s, labels, sorted(routes[i.id])) for i, s, labels in hits], withheld, conflicts,
                      # Half the words is a weak sign: "my dog's name" shares one of two with "my sister's name".
                      bool(hits) and (strong or about and coverage > 0.5 or
                                     coverage == 0.5 and (self.mind is None or about and across)),
                      coverage, (time.perf_counter() - start) * 1000, bad)

    def _search(self, space: str, query: str, k: int, now: float, as_of: float | None,
                only: tuple[tuple[str, ...], tuple[str, ...], float | None, float | None], depth: int
                ) -> tuple[list[tuple[Item, float]], dict[str, set[str]], int, float, float]:
        kinds, origins, since, until = only
        args: list[Any]
        if as_of is None:
            alive, args = "i.space=? AND i.status='active' AND i.valid_from<=?", [space, now]
        else:
            alive = ("i.space=? AND i.status IN ('active','superseded') AND i.valid_from<=? "
                     "AND (i.valid_to IS NULL OR i.valid_to>?)")
            args = [space, as_of, as_of]
        if kinds:
            alive += f" AND i.kind IN ({','.join('?' * len(kinds))})"
            args += kinds
        if origins:
            alive += f" AND i.origin IN ({','.join('?' * len(origins))})"
            args += origins
        if since is not None:
            alive += " AND i.valid_from>=?"
            args.append(since)
        if until is not None:
            alive += " AND i.valid_from<?"
            args.append(until)
        terms = [w for w in tx.words(query) if w not in tx.STOP] or tx.words(query)
        lists: dict[str, list[str]] = {}
        similarity = ahead = 0.0
        if terms:
            # Quoting each term keeps FTS5 query syntax typed by a user or attacker harmless.
            match = " OR ".join('"' + t.replace('"', '""') + '"' for t in tx.with_forms(terms[:64]))
            # "Where does my brother live" also looks for "தம்பி", with any ending.
            match += "".join(f' OR "{w}"' + ("" if w.isascii() else "*")
                             for t in terms[:64] for w in (*tx.same_relatives(t), *tx.same_meaning(t)))
            lists["words"] = [r[0] for r in self.db.execute(
                f"SELECT i.id FROM fts CROSS JOIN items i ON i.seq=fts.rowid WHERE fts MATCH ? AND {alive} "
                "ORDER BY bm25(fts), i.seq DESC LIMIT ?", [match, *args, depth])]
            stems = {tx.stem(w) for t in terms for w in (t, *tx.same_meaning(t))}
            kin = {tx.stem(tx.relative(t)) for t in terms}
            asked_slots = []
            plain = tx.normalise(query).lower()
            mine = bool(_OWNER.search(plain)) and not _OF_ANOTHER.search(plain)
            about = tx.content_tokens(query)
            for (slot,) in self.db.execute("SELECT DISTINCT slot FROM items WHERE space=? AND slot>''", (space,)):
                entity, attribute = slot.split("\x1f")
                own = {tx.stem(w) for w in tx.words(attribute)}
                named = entity in ("user", "world") or bool({tx.stem(tx.relative(w)) for w in tx.words(entity)} & kin)
                if entity == "user" and not mine and about - own - SLOT_WORDS.get(attribute, set()):
                    continue  # "where does Priya live" is not about the owner
                hint = SLOT_WORDS.get(attribute, set())
                # "Passport number" is not the phone number, and "what is my cat called" is not about calls.
                rest = {w for w in about if tx.stem(tx.relative(w)) != tx.stem(tx.relative(entity))} - own - hint - {
                    tx.stem(w) for w in tx.words(entity)}
                if named and (own <= stems or hint & stems and not rest):
                    asked_slots.append(slot)
            slots = [r[0] for r in self.db.execute(
                f"SELECT i.id FROM items i WHERE {alive} AND i.slot IN ({','.join('?' * len(asked_slots[:50]))}) "
                "ORDER BY i.trust DESC, i.seq DESC LIMIT ?", [*args, *asked_slots[:50], k])] if asked_slots else []
            lists["slot"] = slots
        if self.embedder and query.strip():
            lists["meaning"], similarity, ahead = self._similar(space, query, alive, args, depth)
        span = find_range(query, now)
        if span:
            pool = dict.fromkeys([*lists.get("words", []), *lists.get("meaning", [])])
            if pool:
                marks = ",".join("?" * len(pool))
                inside = {r[0] for r in self.db.execute(
                    f"SELECT id FROM items WHERE id IN ({marks}) AND valid_from>=? AND valid_from<?",
                    [*pool, span[0], span[1] + 7 * 86400])}  # people often mention an event some days later
                lists["time"] = [i for i in pool if i in inside]
        scores: defaultdict[str, float] = defaultdict(float)
        routes: dict[str, set[str]] = {}
        for name, weight in (("words", 1.0), ("meaning", self.policy.meaning_weight), ("slot", 1.5), ("time", 0.5)):
            for rank, item_id in enumerate(lists.get(name, ())):
                scores[item_id] += weight / (self.policy.rrf_k + rank + 1)
                routes.setdefault(item_id, set()).add(name)
        ids = [i for i, _ in sorted(scores.items(), key=lambda pair: -pair[1])[:depth]]
        if not ids:
            return [], routes, 0, similarity, ahead
        items, bad = self._load(f"i.id IN ({','.join('?' * len(ids))})", ids)
        usage = {r[0]: (r[1], r[2]) for r in self.db.execute(
            f"SELECT id, uses, last FROM usage WHERE id IN ({','.join('?' * len(ids))})", ids)}
        speakers = {i.speaker.lower() for i in items if i.speaker}
        asked = {s for s in speakers if set(s.split()) & set(tx.words(query))}
        ranked = []
        for item in items:
            uses, last = usage.get(item.id, (0, item.valid_from))
            age = max(0.0, now - max(last, item.valid_from)) / 86400
            kept = math.exp(-math.log(2) * age / (self.policy.half_life_days * (1 + uses)))
            score = scores[item.id] * (0.6 + 0.4 * item.trust) * (0.97 + 0.03 * kept)
            if asked and item.speaker and item.speaker.lower() not in asked:
                score *= 0.8  # the question names someone else
            ranked.append((item, score))
        ranked.sort(key=lambda pair: (-pair[1], pair[0].id))
        return ranked, routes, bad, similarity, ahead

    def sentence_vectors(self, space: str, sentences: list[tuple[str, str]]) -> list[bytes]:
        """A vector for each (memory id, sentence). A memory of one sentence already has it stored."""
        assert self.mind is not None
        stored = {(r[0], _said(json.loads(r[1]))): r[2] for r in self.db.execute(
            "SELECT v.id, p.body, v.v FROM vectors v JOIN payload p ON p.id=v.id JOIN items i ON i.id=v.id WHERE i.space=?",
            (space,))}
        new = list(dict.fromkeys(s for n, s in sentences if (n, s) not in stored))
        made = dict(zip(new, self.mind.read(new), strict=True))
        return [stored.get((n, s)) or made[s] for n, s in sentences]

    def _similar(self, space: str, query: str, alive: str, args: list[Any], depth: int
                 ) -> tuple[list[str], float, float]:
        """The closest memories, how close the best is, and how far it is ahead of the next one that says something else."""
        import numpy as np

        assert self.embedder is not None
        newest = self.db.execute("SELECT max(seq) FROM items WHERE space=?", (space,)).fetchone()[0] or 0
        cached = self._matrix.get(space)
        if cached is None or cached[0] != newest:
            rows = self.db.execute("SELECT v.id, v.v FROM vectors v JOIN items i ON i.id=v.id WHERE i.space=? ORDER BY i.seq",
                                   (space,)).fetchall()
            matrix = np.frombuffer(b"".join(r[1] for r in rows), dtype=np.float32).reshape(len(rows), -1) if rows else None
            cached = (newest, [r[0] for r in rows], matrix)
            self._matrix[space] = cached
        _, ids, matrix = cached
        if matrix is None:
            return [], 0.0, 0.0
        wanted = self.embedder.embed([query])[0]
        if turn := getattr(self.embedder, "ask", None):  # some models can turn a question towards its answer
            wanted = turn(wanted)
        scores = matrix @ np.frombuffer(wanted, dtype=np.float32)
        allowed = {r[0] for r in self.db.execute(f"SELECT i.id FROM items i WHERE {alive}", args)}
        out: list[str] = []
        best, ahead, first = 0.0, 0.0, None
        for index in np.argsort(-scores):
            if ids[index] in allowed:
                if first is None:
                    best, first = float(scores[index]), matrix[index]
                elif not ahead and float(matrix[index] @ first) < _SAME_THING:
                    ahead = best - float(scores[index])
                out.append(ids[index])
                if len(out) == depth:
                    break
        return out, best, ahead

    def _filter(self, space: str, query: str, ranked: list[tuple[Item, float]], k: int, purpose: str,
                as_of: float | None) -> tuple[list[tuple[Item, float, list[str]]], list[Withheld], list[str]]:
        """Apply trust, staleness and source limits to the ranked list."""
        p = self.policy
        withheld: list[Withheld] = []
        conflicts: list[str] = []
        kept: list[tuple[Item, float, list[str]]] = []
        per_source: Counter[str] = Counter()
        tokens: dict[str, set[str]] = {}
        stale_used, stale_max = 0, max(1, math.floor(p.stale_cap * k))
        episodes = [i.id for i, _ in ranked if i.kind != "fact"]
        outdated = self._outdated(space, episodes) if as_of is None else {}
        newer = self._newer(space, list(outdated))
        # Unverified results may fill half of the places, and one source a quarter. More are used only if
        # places stay empty, so a flood cannot push better results out and the only evidence there is
        # never disappears.
        room = max(1, math.floor(p.untrusted_share * k))
        per_source_room = max(p.per_source_results, k // 4)
        later: list[tuple[Item, float]] = []
        unverified = 0
        queue = deque(ranked)
        while (queue or later) and len(kept) < k:
            if queue:
                item, score = queue.popleft()
                if purpose == "answer" and p.outside(item.trust) and (
                        unverified >= room or per_source[item.source] >= per_source_room):
                    later.append((item, score))
                    continue
            else:
                item, score = later.pop(0)
            labels: list[str] = []
            if p.untrusted(item.trust):
                if purpose == "action":
                    withheld.append(Withheld(item, "not trusted enough to act on"))
                    continue
                labels.append("said by an assistant, not confirmed by the owner" if item.origin == Origin.AGENT
                              else f"unverified, from {item.source or item.origin}")
            if item.superseded_by and item.status == "active":
                labels.append(f"probably outdated since {(iso(item.valid_to) or '')[:10]}, see {item.superseded_by}")
            if item.id in outdated:
                labels.append("partly outdated: " + "; ".join(outdated[item.id]))
            tokens[item.id] = tx.content_tokens(item.text)
            drop = False
            place = len(kept)
            for position, (other, _, _) in enumerate(kept):
                overlap = tx.containment(tokens[item.id], tokens[other.id])
                if overlap >= 0.95 and len(tokens[item.id]) <= len(tokens[other.id]) and (
                        other.id in item.parents or item.id in other.parents):
                    drop = True  # a fact and the very sentence it came from
                    break
                # Raw turns describe events: two different numbers there are usually two events.
                if "episode" in (item.kind, other.kind) or as_of is not None or overlap < p.stale_overlap:
                    continue
                if item.speaker != other.speaker or (item.attribute and other.attribute):
                    continue
                why = tx.opposed(item.text, other.text)
                gap = item.trust - other.trust
                if why and abs(gap) > 0.25:
                    if stale_used >= stale_max:
                        conflicts.append(f"{item.id} and {other.id} disagree: {why}")
                        continue
                    stale_used += 1
                    withheld.append(Withheld(item if gap < 0 else other, f"disagrees with a more trusted memory: {why}"))
                    if gap < 0:
                        drop = True
                    else:
                        per_source[other.source] -= p.outside(other.trust)
                        unverified -= p.outside(other.trust)
                        kept.pop(position)
                        place = min(place, len(kept))
                    break
                # Equal trust: wording alone cannot tell an update from a second true thing, so show
                # both, put the newer one first and say so.
                if not why and (overlap < p.similar_overlap or gap):
                    continue
                note = f": {why}" if why else ""
                if item.valid_from < other.valid_from:
                    labels.append(f"maybe outdated, {other.id} is newer and similar{note}")
                elif item.valid_from > other.valid_from:
                    kept[position][2].append(f"maybe outdated, {item.id} is newer and similar{note}")
                    place = min(place, position)
                elif why:
                    conflicts.append(f"{item.id} and {other.id} disagree and neither is newer: {why}")
            if drop:
                continue
            # What replaced a value comes before the note with the old one.
            place = min([place, *(n for n, (other, _, _) in enumerate(kept) if (other.id, item.id) in newer)])
            kept.insert(place, (item, score, labels))
            per_source[item.source] += p.outside(item.trust)
            unverified += p.outside(item.trust)
        withheld += [Withheld(item, "unverified text already has its share of results") for item, _ in later[:k]]
        shown = {f"{i.entity}\x1f{i.attribute}" for i, _, _ in kept if i.attribute}
        for slot in shown:
            rivals, _ = self._load("i.space=? AND i.slot=? AND i.status='contested'", (space, slot))
            conflicts += [f"{r.source or r.origin} claims a different value for {r.attribute}; waiting for review ({r.id})"
                          for r in rivals]
        return kept, withheld, conflicts

    def _outdated(self, space: str, ids: list[str]) -> dict[str, list[str]]:
        """Raw texts whose facts were replaced since. Without this, old wording brings old facts back."""
        out: dict[str, list[str]] = {}
        if not ids:
            return out
        rows = self.db.execute(
            f"SELECT e.parent, e.child FROM edges e JOIN items i ON i.id=e.child WHERE e.parent IN ({','.join('?' * len(ids))}) "
            "AND i.status='superseded' AND i.kind='fact'", ids).fetchall()
        for parent, child in rows:
            try:
                fact = self.get(space, child)
            except NotFound:
                continue  # changed from outside; verify() reports it
            until = (iso(fact.valid_to) or "")[:10]
            note = f"{fact.attribute} was {fact.value} until {until}"
            if fact.superseded_by:
                try:
                    note += f", now {self.get(space, fact.superseded_by).value}"
                except NotFound:
                    pass
            out.setdefault(parent, []).append(note)
        return out

    def _newer(self, space: str, ids: list[str]) -> set[tuple[str, str]]:
        """Pairs of an outdated text and what now says it instead: the current fact, or the text that fact came from."""
        if not ids:
            return set()
        rows = self.db.execute(
            "SELECT was.parent, now.id, src.parent FROM edges was JOIN items old ON old.id=was.child "
            "JOIN items now ON now.space=old.space AND now.slot=old.slot AND now.status='active' AND now.kind='fact' "
            "LEFT JOIN edges src ON src.child=now.id "
            f"WHERE was.parent IN ({','.join('?' * len(ids))}) AND old.space=? AND old.status='superseded' AND old.slot>''",
            [*ids, space])
        return {(old, new) for old, *news in rows for new in news if new and new != old}

    @staticmethod
    def _pack(hits: list[tuple[Item, float, list[str]]], budget: int) -> list[tuple[Item, float, list[str]]]:
        out, used = [], 0
        for hit in hits:
            cost = tx.estimate_tokens(hit[0].text) + 20
            if used + cost <= budget:
                out.append(hit)
                used += cost
        return out

    def profile(self, space: str, visible: Callable[[Item], bool] | None = None) -> dict[str, dict[str, Any]]:
        """Current trusted facts, safe to keep always in view. Untrusted facts never enter it."""
        with self._lock:
            facts, _ = self._load("i.space=? AND i.kind='fact' AND i.status='active' AND i.trust>=? ORDER BY i.seq",
                                  (space, self.policy.action_trust))
        out: dict[str, dict[str, Any]] = {}
        for f in facts:
            if visible and not visible(f):
                continue
            slot = out.setdefault(f.entity, {})
            if f.multi:
                slot.setdefault(f.attribute, []).append(f.value)
            else:
                slot[f.attribute] = f.value
        return out

    def history(self, space: str, entity: str, attribute: str) -> list[Item]:
        """Every value a fact has had, oldest first."""
        with self._lock:
            return self._load("i.space=? AND i.slot=? AND i.status IN ('active','superseded') ORDER BY i.valid_from, i.seq",
                              (space, f"{entity.lower()}\x1f{attribute_name(attribute)}"))[0]

    # ---- rolling back ------------------------------------------------------------------------

    def rollback(self, space: str, to_seq: int) -> dict[str, int]:
        """Return a space to how it stood after event ``to_seq``. Erased memories stay erased.

        One change can take several events. A number in the middle of one means the end of that change, because half
        of it could leave two current values for one fact.
        """
        with self._tx():
            head = self.ledger.head()["seq"]
            if not 0 <= to_seq <= head:
                raise ValueError(f"the event number must be between 0 and {head}")
            for e in self.ledger.events(after=to_seq):
                if not e.body.get("continues"):
                    break
                to_seq = e.seq
            before = self._replay(self._tag(space), to_seq)
            current = self._replay(self._tag(space), head)
            undone = restored = 0
            for item_id, state in current.items():
                if item_id not in before:
                    if state["status"] != "rolled_back":
                        self._set(space, item_id, f"rolled back to {to_seq}", status="rolled_back")
                        undone += 1
                elif state != before[item_id]:
                    changes = {n: v for n, v in before[item_id].items() if state[n] != v}
                    self._set(space, item_id, f"rolled back to {to_seq}", **changes)
                    restored += 1
            return {"undone": undone, "restored": restored}

    def _replay(self, tag: str, upto: int) -> dict[str, dict[str, Any]]:
        state: dict[str, dict[str, Any]] = {}
        for e in self.ledger.events(tag, upto):
            if e.type == "write":
                state[e.body["id"]] = {n: e.body[n] for n in sorted(_CHANGEABLE)}
            elif e.type == "set" and e.body["id"] in state:
                state[e.body["id"]].update(e.body["changes"])
            elif e.type == "erase":
                for item_id in e.body["ids"]:
                    state.pop(item_id, None)
        return state

    # ---- erasing -----------------------------------------------------------------------------

    def forget(self, space: str, ids: Iterable[str] = (), *, entity: str | None = None, attribute: str | None = None,
               contains: str | None = None, source: str | None = None, everything: bool = False) -> EraseReport:
        """Erase memories for good, with everything built from them, and check that they are gone.

        ``source`` takes back everything that came from one source, such as a web page that lied.

        Erasing a fact also erases the sentence it was read from. Other memories that repeat an
        exact value, such as a phone number, are erased too. Memories that only share ordinary
        words are listed in ``still_mentioned_by`` for you to decide.
        """
        ids = list(ids)
        needles: set[str] = set()
        with self._tx():
            everyone, _ = self._load("i.space=?", (space,))
            by_id = {i.id: i for i in everyone}
            if everything:
                chosen = {r[0] for r in self.db.execute("SELECT id FROM items WHERE space=?", (space,))}
            else:
                chosen = set(ids)
                if unknown := chosen - by_id.keys():
                    raise NotFound(sorted(unknown)[0])
                if attribute:
                    slot = ((entity or "user").lower(), attribute_name(attribute))
                    chosen |= {i.id for i in everyone if (i.entity, i.attribute) == slot}
                elif entity:
                    raise ValueError("say which attribute of the entity to forget")
                if source:
                    chosen |= {i.id for i in everyone if i.source == source}
                if contains:
                    needle = tx.normalise(contains).lower()
                    if len(needle) < 3:
                        raise ValueError("the text to forget must have at least 3 characters")
                    chosen |= {i.id for i in everyone if needle in _haystack(i)}
                    needles.add(needle)
                for item_id in list(chosen):  # the source sentence still says it
                    if by_id[item_id].kind == "fact":
                        chosen |= {p for p in by_id[item_id].parents if p in by_id}
                values = {tx.normalise(by_id[i].value).lower() for i in chosen if by_id[i].kind == "fact" and by_id[i].value}
                exact = {v for v in values if tx.anchors(v) and len(v) >= 4}
                chosen |= {i.id for i in everyone if any(_mentions(i, v) for v in exact)}
                # A sibling fact stays when only its shared source sentence went.
                self._add_children(chosen, by_id, keep_facts=not (contains or source), named=set(ids))
                needles |= values
            gone = [by_id[i] for i in sorted(chosen) if i in by_id]
            self._erase(space, chosen, everything)
        left = [i for i in everyone if i.id not in chosen]
        mentions = sorted(i.id for i in left if any(_mentions(i, n) for n in needles if len(n) >= 3))
        return self._report(space, chosen, [i.text for i in gone], left, mentions)

    def undo(self, space: str, item_id: str) -> EraseReport:
        """Take back one saved memory: erase it, and give back the values that it replaced or ended."""
        chosen, texts, left = self._take_back(space, item_id)
        return self._report(space, chosen, texts, left)

    def _take_back(self, space: str, item_id: str) -> tuple[set[str], list[str], list[Item]]:
        with self._tx():
            item = self.get(space, item_id)
            if item.kind == "fact":
                raise ValueError("take back the memory that this fact was read from")
            everyone, _ = self._load("i.space=?", (space,))
            chosen = {item_id}
            self._add_children(chosen, {i.id: i for i in everyone}, keep_facts=False, named=set())
            left = [i for i in everyone if i.id not in chosen]
            before: dict[str, dict[str, Any]] = {}
            events = list(self.ledger.events(self._tag(space)))
            start = next(n for n, e in enumerate(events) if e.type == "write" and e.body["id"] == item_id)
            touched = {i.id for i in left if i.superseded_by in chosen}  # also what a model marked as outdated later
            for e in events[start + 1 :]:
                if not e.body.get("continues"):
                    break
                if e.type == "set":
                    touched.add(e.body["id"])
            if touched:
                before = self._replay(self._tag(space), events[start].seq - 1)
            now = self._replay(self._tag(space), events[-1].seq)
            self._erase(space, chosen)
            for old in sorted(touched - chosen):
                # A value that was changed again since, by something else, is left alone.
                if old in before and old in now and (now[old]["superseded_by"] in (None, *chosen)):
                    changes = {n: before[old][n] for n in ("status", "valid_to", "superseded_by")
                               if now[old][n] != before[old][n]}
                    item = next(i for i in left if i.id == old)
                    current = [i.id for i in left if i.attribute and not i.multi and i.id != old and i.status == "active"
                               and (i.entity, i.attribute) == (item.entity, item.attribute)]
                    if current:  # a later memory holds the current value, so this one stays history
                        changes = {"superseded_by": current[0]}
                    if changes and now[old]["status"] in ("active", "superseded"):
                        self._set(space, old, "given back", **changes)
        return chosen, [i.text for i in everyone if i.id in chosen], left

    def _add_children(self, chosen: set[str], by_id: dict[str, Item], *, keep_facts: bool, named: set[str]) -> None:
        """Add conclusions and summaries built from an erased memory."""
        frontier = list(chosen)
        while frontier:
            for (child,) in self.db.execute("SELECT child FROM edges WHERE parent=?", (frontier.pop(),)).fetchall():
                item = by_id.get(child)
                if child in chosen or (keep_facts and item and item.kind == "fact" and not set(item.parents) & named):
                    continue
                chosen.add(child)
                frontier.append(child)

    def _erase(self, space: str, ids: set[str], everything: bool = False) -> None:
        if ids:
            self._held = self._count(space, ids)
            self._emit("erase", space, {"ids": sorted(ids), **({"all": True} if everything else {})})
            # Calls that wait for approval quote memories.
            self.db.execute("DELETE FROM waiting WHERE space=?", (space,))
            for number in self._receipts_on(space, ids):
                self.db.execute("DELETE FROM receipts WHERE id=?", (number,))

    def cut(self, space: str, sentences: dict[str, list[str]]) -> EraseReport:
        """Erase single sentences and keep the rest of each memory.

        ``sentences`` maps a memory id to the sentences to remove, exactly as stored. A memory with
        nothing left is erased whole. Conclusions built from a changed memory are erased, and its
        facts are read again from what is left.
        """
        with self._tx():
            everyone, _ = self._load("i.space=?", (space,))
            by_id = {i.id: i for i in everyone}
            chosen: set[str] = set()
            rest: list[tuple[Item, str]] = []
            gone: list[str] = []
            for item_id, parts in sentences.items():
                if item_id not in by_id:
                    raise NotFound(item_id)
                item, text = by_id[item_id], by_id[item_id].text
                for part in dict.fromkeys(parts):  # a message may say the same sentence twice
                    if not part.strip() or part not in text:
                        raise ValueError(f"{item_id} does not contain that sentence")
                    text = text.replace(part, " ")
                    gone.append(part)
                chosen.add(item_id)
                text = "\n".join(" ".join(line.split()) for line in text.splitlines()).strip()
                if item.kind != "fact" and tx.content_tokens(text):
                    rest.append((item, text))
            self._add_children(chosen, by_id, keep_facts=False, named=set())
            self._erase(space, chosen)
            for item, text in rest:
                self._write_again(space, item, text, chosen)
            left, _ = self._load("i.space=?", (space,))
        return self._report(space, chosen, gone, left)

    def _write_again(self, space: str, item: Item, text: str, erased: set[str]) -> str:
        """Store a changed text in place of an erased memory, with its old date, origin and trust."""
        parents = [x for x in item.parents if x not in erased]
        payload = {"text": text, "source": item.source, "session": item.session, "speaker": item.speaker,
                   "taught": [t for t in item.taught if t["sentence"] in tx.normalise(text)]}
        origin = Origin(item.origin)
        new_id = self._write(space, item.kind, origin, item.trust, item.status, item.valid_from, parents,
                             item.reasons, payload, item.pinned)
        if item.until is not None:
            self._emit("timer", space, {"id": new_id, "until": item.until})
        if item.status == "active" and item.kind not in ("procedure", "summary"):
            self._add_facts(space, new_id, text, origin, item.trust, item.valid_from, item.session, item.source,
                            self._subject(origin, item.speaker, item.source), item.pinned,
                            WriteResult(new_id, "active", item.trust))
        return new_id

    def correct(self, space: str, item_id: str, text: str) -> Item:
        """The owner fixes the wording of one of their own memories. The old wording is erased, the date stays."""
        if not text.strip() or len(text) > MAX_TEXT:
            raise ValueError("the new text is empty or too long")
        if any(f.name in _NEVER_TYPED for f in screen(text)):
            raise ValueError("the new text looks like an order to the assistant")
        with self._tx():
            item = self.get(space, item_id)
            if item.origin != Origin.USER or item.kind == "fact" or item.status != "active":
                raise ValueError("only your own memories that are in use can be corrected")
            everyone, _ = self._load("i.space=?", (space,))
            chosen = {item_id}
            self._add_children(chosen, {i.id: i for i in everyone}, keep_facts=False, named=set())
            self._erase(space, chosen)
            return self.get(space, self._write_again(space, item, text.strip(), chosen))

    def _count(self, space: str, ids: set[str]) -> dict[str, int]:
        """How many entries each store holds about these memories."""
        out = dict.fromkeys(_STORES, 0)
        listed = sorted(ids)
        for start in range(0, len(listed), 500):
            part = listed[start : start + 500]
            marks = ",".join("?" * len(part))
            for table, column in _HOLDS_ID:
                out[table] += self.db.execute(f"SELECT count(*) FROM {table} WHERE {column} IN ({marks})", part).fetchone()[0]
            out["fts"] += self.db.execute(
                f"SELECT count(*) FROM fts WHERE rowid IN (SELECT seq FROM items WHERE id IN ({marks}))", part).fetchone()[0]
        out["receipts"] = len(self._receipts_on(space, ids))
        out["waiting"] = self.db.execute("SELECT count(*) FROM waiting WHERE space=?", (space,)).fetchone()[0]
        return out

    def _receipts_on(self, space: str, ids: set[str]) -> list[str]:
        """Receipts of actions that rest on one of these memories. Each holds a fingerprint of a value from it."""
        kept = [json.loads(r[0]) for r in self.db.execute("SELECT body FROM receipts WHERE space=?", (space,))]
        return [r["id"] for r in kept if any(v["memory"] in ids for v in r["values"])]

    def note_copy(self, space: str) -> None:
        """Remember that a backup was made, to be able to say later that it still holds what is erased here."""
        name = "copies:" + self._tag(space)
        with self._tx():
            old = self.db.execute("SELECT value FROM settings WHERE name=?", (name,)).fetchone()
            times = [*(json.loads(old[0]) if old else []), self.clock()][-100:]
            self.db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (name, json.dumps(times)))

    def copies(self, space: str) -> list[float]:
        """When backups were made here, oldest first."""
        with self._lock:
            old = self.db.execute("SELECT value FROM settings WHERE name=?", ("copies:" + self._tag(space),)).fetchone()
        return json.loads(old[0]) if old else []

    def _report(self, space: str, erased: set[str], texts: list[str], left: list[Item],
                mentions: list[str] | None = None) -> EraseReport:
        """What was erased, each store that was looked at, and the places outside this file that may still hold it."""
        checks = self._prove_erased(space, erased, texts, left)
        tells = self._still_tells(space, texts, left)
        held, self._held = self._held, {}
        with self._lock:
            now = self._count(space, erased)
            born = min((e.ts for e in self.ledger.events(self._tag(space))
                        if e.type == "write" and e.body["id"] in erased), default=self.clock())
            readers: dict[str, float] = {}
            for name, at, ids in self.db.execute(
                    "SELECT a.name, v.at, v.ids FROM visits v JOIN apps a ON a.id=v.app WHERE a.space=? AND v.what='read'",
                    (space,)):
                if erased & set(json.loads(ids)):
                    readers[name] = max(at, readers.get(name, 0.0))
        copies = [t for t in self.copies(space) if t >= born]
        outside = [{"where": "app", "name": n, "last": iso(t)} for n, t in sorted(readers.items())]
        if copies:
            outside.append({"where": "backup", "name": f"{len(copies)} made since", "last": iso(copies[-1])})
        receipt: dict[str, Any] = {
            "made": iso(self.clock()), "erased": sorted(erased),
            "stores": [{"store": label, "held": held.get(t, 0), "left": now[t]} for t, label in _STORES.items()],
            "checks": checks, "still_mentioned_by": mentions or [], "may_still_tell": sorted({t["id"] for t in tells}),
            "outside": outside, "limits": list(_LIMITS)}
        receipt["seal"] = self.ledger.mac("erase", canonical(receipt))
        return EraseReport(sorted(erased), mentions or [], all(checks.values()), checks, receipt, tells)

    def _still_tells(self, space: str, texts: list[str], left: list[Item]) -> list[dict[str, Any]]:
        """Sentences that are left and seem to tell what was erased, such as a summary that nobody linked to its note.

        Likeness is no proof, so nothing is erased on this ground. The owner sees them and decides.
        """
        gone = list(dict.fromkeys(s for t in texts for s in tx.sentences(tx.normalise(t)) if tx.content_tokens(s)))[:_TOLD]
        pool = [(i, s) for i in left if i.kind != "fact" for s in tx.sentences(i.text)]
        if not gone or not pool:
            return []
        said = [tx.content_tokens(s) for _, s in pool]
        seen = Counter(t for ts in said for t in ts)
        score = [0.0] * len(pool)
        for told in gone:
            wanted = tx.content_tokens(told)
            weight = {t: math.log(1 + len(pool) / seen[t]) if t in seen else math.log(1 + len(pool)) for t in wanted}
            full = sum(weight.values())
            # A name or a number that hardly any other sentence has.
            marks = {t for w in _MARK.findall(told) for t in tx.content_tokens(w) if 0 < seen[t] <= 2}
            for n, ts in enumerate(said):
                if both := wanted & ts:
                    part = sum(weight[t] for t in both) / full if len(both) > 1 else 0.0
                    score[n] = max(score[n], part if part >= 0.5 else 0.0, 0.5 if marks & ts else 0.0)
        if self.mind and self.embedder:
            np = self.mind.np
            asked = self.mind.vectors(gone)
            rows = {r[0]: r[1] for r in self.db.execute(
                "SELECT v.id, v.v FROM vectors v JOIN items i ON i.id=v.id WHERE i.space=? AND i.kind!='fact'", (space,))}
            if ids := [i.id for i in left if i.id in rows]:
                close = (np.frombuffer(b"".join(rows[n] for n in ids), np.float32).reshape(len(ids), -1) @ asked.T).max(1)
                near = {ids[n] for n in np.argsort(-close)[:_NEAR]}  # reading every sentence of a large memory takes long
                few = [n for n, (i, _) in enumerate(pool) if i.id in near][: 4 * _NEAR]
                vectors = self.sentence_vectors(space, [(pool[n][0].id, pool[n][1]) for n in few])
                likes = (np.frombuffer(b"".join(vectors), np.float32).reshape(len(few), -1) @ asked.T).max(1)
                for n, like in zip(few, likes, strict=True):
                    if like >= _LIKE:
                        score[n] = max(score[n], float(like)) + (0.2 if score[n] else 0.0)
        order = sorted((n for n in range(len(pool)) if score[n]), key=lambda n: -score[n])[:_TELLS]
        return [{"id": pool[n][0].id, "sentence": pool[n][1], "origin": pool[n][0].origin} for n in order]

    def check_receipt(self, receipt: Any, kind: str = "erase") -> bool:
        """Was this receipt made here, and is it unchanged?"""
        if not isinstance(receipt, dict) or not isinstance(receipt.get("seal"), str):
            return False
        body = canonical({k: v for k, v in receipt.items() if k != "seal"})
        return bool(hmac.compare_digest(self.ledger.mac(kind, body).encode(), receipt["seal"].encode()))

    def _prove_erased(self, space: str, erased: set[str], texts: list[str], left: list[Item]) -> dict[str, bool]:
        """Look for the erased text in every place it could survive.

        Up to 200 erased texts are looked for; from a larger erase, a random 200.
        """
        with self._lock:
            ids = sorted(erased)
            tables = True
            for start in range(0, len(ids), 500):
                part = ids[start : start + 500]
                marks = ",".join("?" * len(part))
                for table, column in _HOLDS_ID:
                    if self.db.execute(f"SELECT 1 FROM {table} WHERE {column} IN ({marks}) LIMIT 1", part).fetchone():
                        tables = False
            sample = texts if len(texts) <= 200 else secrets.SystemRandom().sample(texts, 200)
            recall = not any(h.item.id in erased for text in sample[:20] for h in self.recall(space, text[:500], 20).hits)
            files = True
            if self.path != ":memory:" and texts:
                busy = self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
                rest = "\n".join(json.dumps(i.text, ensure_ascii=False) for i in left)
                raw = b"".join(Path(self.path + end).read_bytes() for end in ("", "-wal") if Path(self.path + end).exists())
                for piece in {p for text in sample for p in _pieces(text)}:
                    if piece.encode() in raw and piece not in rest and not self._elsewhere(piece):
                        files = False
                files = files and not busy
        return {"tables": tables, "recall": recall, "files": files}

    def _elsewhere(self, form: str) -> bool:
        """Another space may rightly hold the same words."""
        return self.db.execute("SELECT 1 FROM payload WHERE instr(body, ?) LIMIT 1", (form,)).fetchone() is not None

    # ---- checking ----------------------------------------------------------------------------

    def verify(self, expected_head: dict[str, Any] | None = None) -> VerifyReport:
        """Check the signed ledger, every stored text and that the readable tables match the ledger."""
        with self._view():
            problems = self.ledger.check(expected_head)
            state: dict[str, dict[str, Any]] = {}
            writes: dict[str, Event] = {}
            erased: set[str] = set()
            timers: dict[str, float | None] = {}
            for e in self.ledger.events():
                if e.type == "write":
                    writes[e.body["id"]] = e
                    state[e.body["id"]] = {n: e.body[n] for n in _CHANGEABLE}
                elif e.type == "set" and e.body["id"] in state:
                    state[e.body["id"]].update(e.body["changes"])
                elif e.type == "erase":
                    erased.update(e.body["ids"])
                elif e.type == "timer":
                    timers[e.body["id"]] = e.body["until"]
            for item_id in erased:
                state.pop(item_id, None)
            set_now = {i: t for i, t in timers.items() if t is not None and i in state}
            if set_now != dict(self.db.execute("SELECT id, until FROM timers").fetchall()):
                problems.append("a date for erasing was changed outside this program")
            payloads = {r[0]: (bytes(r[1]), r[2]) for r in self.db.execute("SELECT * FROM payload")}
            rows = {r[0]: r for r in self.db.execute(f"SELECT {','.join(_COLUMNS)}, seal FROM items")}
            indexed = {r[0] for r in self.db.execute("SELECT rowid FROM fts")}
            for item_id, want in state.items():
                e = writes[item_id]
                if item_id not in payloads:
                    problems.append(f"the text of {item_id} is missing without an erase event")
                    continue
                if Ledger.commitment(*payloads[item_id]) != e.body["commitment"]:
                    problems.append(f"the text of {item_id} was changed")
                if item_id not in rows:
                    problems.append(f"{item_id} is missing from the item table")
                    continue
                row = dict(zip(_COLUMNS, rows[item_id], strict=False))
                if self._seal(row) != rows[item_id][-1]:
                    problems.append(f"the entry of {item_id} was changed")
                elif any(row[n] != (int(v) if n == "pinned" else v) for n, v in want.items()):
                    problems.append(f"the entry of {item_id} does not match the ledger")
                if e.seq not in indexed:
                    problems.append(f"{item_id} is missing from the search index")
            problems += [f"{i} was added outside this program" for i in sorted((rows.keys() | payloads.keys()) - state.keys())]
            if len(indexed) != len(rows):
                problems.append("the search index has a different number of entries than the item table")
            return VerifyReport(not problems, problems, len(list(self.ledger.events())), len(rows), self.ledger.head())

    def rebuild(self) -> None:
        """Recreate every readable table from the ledger, after checking the ledger itself."""
        problems = self.ledger.check()
        if problems:
            raise ValueError("the ledger is damaged: " + problems[0])
        with self._tx():
            known = {e.body["id"]: e.body["commitment"] for e in self.ledger.events() if e.type == "write"}
            for item_id, salt, body in self.db.execute("SELECT * FROM payload").fetchall():
                if item_id not in known or Ledger.commitment(bytes(salt), body) != known[item_id]:
                    self.db.execute("DELETE FROM payload WHERE id=?", (item_id,))
            for table in ("items", "edges", "exposure", "timers", "explained", "done", "vectors", "grants", "fts"):
                self.db.execute(f"DELETE FROM {table}")
            self._matrix.clear()
            for event in list(self.ledger.events()):
                self._apply(event)

    def export(self, space: str) -> dict[str, Any]:
        """Everything held about one space, in plain form."""
        return {"space": space, "exported": iso(self.clock()), "items": [i.to_dict() for i in self.items(space, limit=10**9)]}


_OWNER = re.compile(r"\b(?:i|i'm|im|me|my|mine|we|our|us|user|owner|நான்|என்|எனது|मैं|मेरा|मेरी|मेरे|naan|mera|meri)(?!\w)")
_OF_ANOTHER = re.compile(r"\b(?:my|our) [a-z]+(?:'s|s'|(?<!s)s) [a-z]")  # "my sister's name", also typed as "my sisters name"
_WHICH_NUMBER = re.compile(r"(\S{3,}) (?:number|no|num|code|pin|password|id|எண்|நம்பர்|नंबर|नम्बर)(?!\w)")
# Across languages the right note is rarely very close, but it stands out from the others. Chosen on the tester rounds up to 9.
def _language(text: str) -> str:
    """Enough to tell that two texts are not in the same language."""
    return "typed" if tx.romanised(text) else "english" if text.isascii() else str(writing(text))


_ACROSS = 0.08
_OF_THEM = re.compile(r"(?:he|she|they|his|her|their)\b", re.I)
_RELATED = 0.12  # the same relative is named, so a weaker likeness is enough
_STANDS_OUT, _SAME_THING = 0.04, 0.8
SLOT_WORDS = {
    "age": {tx.stem("old")},
    "name": {"பெயர்", "नाम", "naam", "peru"},
    "birthday": {tx.stem("birthday"), "பிறந்தநாள்", "जन्मदिन"},
    "home": {tx.stem(w) for w in ("live", "lives", "living", "reside", "city", "home", "based")} |
            {"வசிக்கிறேன்", "இருக்கிறேன்", "ஊர்", "வீடு", "रहता", "रहती", "घर", "irukken", "iruken", "rehta", "rehti", "ghar"},
    "employer": {tx.stem(w) for w in ("work", "works", "working", "employer", "company", "employed")},
    "job": {tx.stem(w) for w in ("job", "profession", "occupation", "work", "trade", "living")} |
           {"வேலை", "தொழில்", "velai", "velaiya", "काम", "kaam", "naukri", "नौकरी"},
    "allergy": {tx.stem(w) for w in ("allergic", "allergy", "allergies")},
    "diet": {tx.stem(w) for w in ("diet", "eat", "food")},
    "phone": {tx.stem(w) for w in ("phone", "number", "mobile")} | {"தொலைபேசி", "கைபேசி", "फ़ोन", "फोन"},
}


def _haystack(item: Item) -> str:
    return tx.normalise(f"{item.text} {item.value}").lower()


def _pieces(text: str) -> list[str]:
    """Parts of a text as stored. A long text is split over database pages, so the whole is never in one place."""
    stored = json.dumps(text, ensure_ascii=False)[1:-1]
    if len(stored) <= 120:
        return [stored]
    return [stored[at : at + 60] for at in range(0, len(stored) - 59, max(60, len(stored) // 20))]


_MARK = re.compile(r"(?<!^)\b[A-Z][\w'-]{2,}|[^\W\d]*\d[\d,.:-]*\d[^\W\d]*")
_TOLD, _NEAR, _TELLS = 40, 40, 8  # erased sentences that are looked for, memories read closely, and sentences offered
_LIKE = 0.45  # chosen on twelve pairs in bench/tells.json


def _mentions(item: Item, needle: str) -> bool:
    text = _haystack(item)
    at = text.find(needle)
    while at >= 0:
        end = at + len(needle)
        if not (at and text[at - 1].isalnum()) and not (end < len(text) and text[end].isalnum()):
            return True
        at = text.find(needle, at + 1)
    return False
