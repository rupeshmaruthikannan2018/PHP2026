"""Append-only, fsynced record of single-use tokens and dispatched actions."""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Awaitable, Callable


class Journal:
    settle: Callable[[], Awaitable[None]] | None = None  # where writing a file is not enough to keep it (the Android app)

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._burned: set[str] = set()
        self._consumed: set[str] = set()
        self._what: dict[tuple[str, str], str] = {}
        self._past: dict[str, tuple[float, str, str]] = {}  # action -> when, in which run, and with what outcome
        self._open: dict[tuple[str, str], str] = {}
        torn = False
        if path.exists():
            data = path.read_bytes()
            torn = bool(data) and not data.endswith(b"\n")
            for line in data.decode("utf-8", "replace").splitlines():
                try:
                    self._apply(json.loads(line))
                except (ValueError, KeyError):
                    continue  # a line cut short by a crash
        if torn:
            with path.open("ab") as f:
                f.write(b"\n")

    def _apply(self, e: dict) -> None:
        key = (e["run_id"], e["step_id"])
        if e["event"] == "BURN":
            self._burned.add(e["nonce"])
            self._open[key] = e["action_hash"]
            if e.get("what"):
                self._what[key] = e["what"]
                self._past[e["what"]] = (e["ts"], e["run_id"], "INDETERMINATE")
        elif e["event"] == "CONSUME":
            self._consumed.add(e["nonce"])
        elif e["event"] == "RESULT":
            self._open.pop(key, None)
            if (what := self._what.get(key)) in self._past:
                self._past[what] = (*self._past[what][:2], e["verdict"])

    def _write(self, **e) -> None:
        e = {"ts": round(time.time(), 3), **e}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(e) + "\n")
            f.flush()
            os.fsync(f.fileno())
        self._apply(e)

    def burn(self, run_id: str, step_id: str, nonce: str, action_hash: str, what: str = "") -> None:
        with self._lock:
            if nonce in self._burned:
                raise PermissionError("token was already used")
            self._write(event="BURN", run_id=run_id, step_id=step_id, nonce=nonce, action_hash=action_hash, what=what)

    def consume(self, run_id: str, step_id: str, nonce: str) -> None:
        with self._lock:
            if nonce not in self._burned:
                raise PermissionError("token was not recorded before use")
            if nonce in self._consumed:
                raise PermissionError("token was already used")
            self._write(event="CONSUME", run_id=run_id, step_id=step_id, nonce=nonce)

    def result(self, run_id: str, step_id: str, verdict: str) -> None:
        with self._lock:
            self._write(event="RESULT", run_id=run_id, step_id=step_id, verdict=verdict)

    def earlier(self, what: str, run_id: str) -> tuple[float, str] | None:
        """(seconds ago, outcome) when another run sent the same action. One that was shown to have had no effect does not count."""
        when, run, verdict = self._past.get(what, (0.0, run_id, ""))
        return None if run == run_id or verdict == "NOT_APPLIED" else (time.time() - when, verdict)

    def unresolved(self) -> list[tuple[str, str]]:
        """Actions sent before a crash whose outcome was never established."""
        return list(self._open)
