"""An append-only, signed list of everything that happened to the memory.

Each event includes the hash of the one before it and a signature made with a key that is kept
outside the database. Editing, removing or adding an event without the key is therefore visible.
Memory text is never written here: an event holds only a salted fingerprint of it. Deleting the text
and its salt later leaves nothing behind that could be used to guess it.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

GENESIS = "0" * 64


@dataclass(frozen=True)
class Event:
    seq: int
    ts: float
    type: str
    space: str
    body: dict[str, Any]
    prev: str
    hash: str
    sig: str


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def load_key(path: Path) -> bytes:
    """Read the signing key, creating it with owner-only access the first time."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        key = path.read_bytes()
        if len(key) < 32:
            raise ValueError(f"the key file {path} is too short to be a key") from None
        return key
    key = secrets.token_bytes(32)
    with os.fdopen(fd, "wb") as f:
        f.write(key)
    return key


class Ledger:
    SCHEMA = """
    CREATE TABLE IF NOT EXISTS events(
        seq INTEGER PRIMARY KEY, ts REAL NOT NULL, type TEXT NOT NULL, space TEXT NOT NULL,
        body TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL, sig TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS events_space ON events(space, seq);
    """

    def __init__(self, db: sqlite3.Connection, key: bytes) -> None:
        if len(key) < 16:
            raise ValueError("the signing key must have at least 16 bytes")
        self.db = db
        self._key = key

    def mac(self, label: str, message: str) -> str:
        return hmac.new(self._key, f"{label}|{message}".encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def commitment(salt: bytes, body: str) -> str:
        return hmac.new(salt, body.encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def _hash(seq: int, ts: float, type_: str, space: str, body: str, prev: str) -> str:
        return hashlib.sha256(canonical([seq, ts, type_, space, body, prev]).encode()).hexdigest()

    def append(self, type_: str, space: str, body: dict[str, Any], ts: float) -> Event:
        """Add one event. The caller must hold a write transaction."""
        row = self.db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        seq, prev = (row[0] + 1, row[1]) if row else (1, GENESIS)
        text = canonical(body)
        digest = self._hash(seq, ts, type_, space, text, prev)
        sig = self.mac("event", digest)
        self.db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?)",
                        (seq, ts, type_, space, text, prev, digest, sig))
        return Event(seq, ts, type_, space, body, prev, digest, sig)

    def head(self) -> dict[str, Any]:
        """The newest event's number and hash. Keep a copy elsewhere to detect a cut-off ledger."""
        row = self.db.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        return {"seq": row[0], "hash": row[1]} if row else {"seq": 0, "hash": GENESIS}

    def events(self, space: str | None = None, upto: int | None = None, after: int = 0) -> Iterator[Event]:
        sql = "SELECT * FROM events WHERE seq>?"
        args: list[Any] = [after]
        if space is not None:
            sql += " AND space=?"
            args.append(space)
        if upto is not None:
            sql += " AND seq<=?"
            args.append(upto)
        for r in self.db.execute(sql + " ORDER BY seq", args).fetchall():
            yield Event(r[0], r[1], r[2], r[3], json.loads(r[4]), r[5], r[6], r[7])

    def check(self, expected: dict[str, Any] | None = None) -> list[str]:
        """Return every problem found in the chain."""
        problems: list[str] = []
        prev, want = GENESIS, 1
        seen_head = expected is None or expected["seq"] == 0
        for r in self.db.execute("SELECT * FROM events ORDER BY seq"):
            seq, ts, type_, space, body, prev_hash, digest, sig = r
            if seq != want:
                problems.append(f"event {want} is missing")
                want = seq
            if prev_hash != prev:
                problems.append(f"event {seq} does not follow the event before it")
            if self._hash(seq, ts, type_, space, body, prev_hash) != digest:
                problems.append(f"event {seq} was changed")
            elif not hmac.compare_digest(self.mac("event", digest), sig):
                problems.append(f"event {seq} was not written with this key")
            if expected and seq == expected["seq"]:
                seen_head = digest == expected["hash"]
            prev, want = digest, want + 1
        if not seen_head:
            problems.append("the ledger does not contain the saved head: events were removed or replaced")
        return problems
