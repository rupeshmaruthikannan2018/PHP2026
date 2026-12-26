"""SQLite storage.

Every model call repeats the whole conversation so far, so saving requests as
they are grows with the square of the run's length. Messages are stored once by
content hash, and a step only lists what it added to the step before.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import zlib
from pathlib import Path

from .diagnose import Diagnosis
from .trace import Run, Step, ToolResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS blobs(hash TEXT PRIMARY KEY, body BLOB) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS runs(
  id TEXT PRIMARY KEY, created REAL, agent TEXT, model TEXT, status TEXT, reason TEXT,
  source TEXT, steps INTEGER, task TEXT, output TEXT, outside TEXT DEFAULT '[]',
  parallel INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS runs_by_time ON runs(created DESC);
CREATE INDEX IF NOT EXISTS runs_by_status ON runs(status, created DESC);
CREATE TABLE IF NOT EXISTS steps(
  run_id TEXT, n INTEGER, extends INTEGER, messages TEXT, tools TEXT, response TEXT,
  results TEXT, ms INTEGER, tokens INTEGER, replayed INTEGER, PRIMARY KEY(run_id, n)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS diagnoses(
  run_id TEXT PRIMARY KEY, created REAL, verdict TEXT, step INTEGER, body TEXT);
CREATE INDEX IF NOT EXISTS diagnoses_by_verdict ON diagnoses(verdict);
CREATE TABLE IF NOT EXISTS lessons(
  run_id TEXT, step INTEGER, created REAL, body TEXT, PRIMARY KEY(run_id, step));
CREATE TABLE IF NOT EXISTS rules(n INTEGER PRIMARY KEY, body TEXT);
CREATE TABLE IF NOT EXISTS comparisons(n INTEGER PRIMARY KEY, created REAL, body TEXT);
"""


def dump(value) -> str:
    """JSON that keeps key order: tools and prompts can depend on it, and a replay must too."""
    text = json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
    try:
        text.encode()
    except UnicodeEncodeError:  # half of an emoji, as in a model's cut-off reply
        text = json.dumps(value, separators=(",", ":"), default=str)
    return text


def title(task) -> str:
    """The one line a run is listed under."""
    if isinstance(task, dict):
        # The longest text in a task is nearly always the request itself.
        task = max((v for v in task.values() if isinstance(v, str)), key=len, default=json.dumps(task, ensure_ascii=False))
    return str(task)[:160]


def _found(task: str, reason: str, run_id: str, search: str) -> bool:
    """Whether every word of a search is in what the list shows of a run, or it is the run's id."""
    shown = f"{title(json.loads(task))} {reason}".casefold()
    return search == run_id or all(word in shown for word in search.casefold().split())


class Store:
    def __init__(self, path: str | Path = "faultline.db"):
        self.path = str(path)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.create_function("found", 4, _found, deterministic=True)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)
        present = {c["name"] for c in self._db.execute("PRAGMA table_info(runs)")}
        for name, kind in (("outside", "TEXT DEFAULT '[]'"), ("parallel", "INTEGER DEFAULT 0")):
            if name not in present:  # made by an older version
                self._db.execute(f"ALTER TABLE runs ADD COLUMN {name} {kind}")

    def close(self) -> None:
        self._db.close()

    def _put(self, value, blobs: dict) -> str:
        body = dump(value).encode()
        key = hashlib.sha256(body).hexdigest()[:32]
        blobs[key] = body
        return key

    def add(self, *runs: Run) -> None:
        """Save runs in one transaction. Saving a run again replaces it."""
        blobs: dict = {}
        rows, steps = [], []
        for run in runs:
            rows.append((run.id, run.created, run.agent, run.model, run.status, run.reason.encode(errors="replace").decode(), run.source,
                         len(run.steps), dump(run.task), dump(run.output), dump(run.values), int(run.parallel)))
            previous: list[str] = []
            for n, step in enumerate(run.steps):
                keys = [self._put(m, blobs) for m in step.messages]
                shared = len(previous) if keys[:len(previous)] == previous else 0
                steps.append((run.id, n, shared, json.dumps(keys[shared:]), self._put(step.tools, blobs),
                              self._put(step.response, blobs),
                              dump([[r.name, r.args, r.result, r.error] for r in step.results]),
                              step.ms, step.tokens, int(step.replayed)))
                previous = keys
        packed = [(k, zlib.compress(v, 3)) for k, v in blobs.items()]
        with self._lock, self._db:
            self._db.executemany("INSERT OR IGNORE INTO blobs VALUES(?,?)", packed)
            for run in runs:
                self._db.execute("DELETE FROM steps WHERE run_id=?", (run.id,))
            self._db.executemany("INSERT OR REPLACE INTO runs(id,created,agent,model,status,reason,source,steps,task,output,outside,parallel) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            self._db.executemany("INSERT INTO steps VALUES(?,?,?,?,?,?,?,?,?,?)", steps)

    def _blob(self, key: str, cache: dict):
        if key not in cache:
            row = self._db.execute("SELECT body FROM blobs WHERE hash=?", (key,)).fetchone()
            cache[key] = json.loads(zlib.decompress(row["body"]))
        return cache[key]

    def get(self, run_id: str) -> Run | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                return None
            run = Run(task=json.loads(row["task"]), status=row["status"], reason=row["reason"],
                      output=json.loads(row["output"]), id=row["id"], created=row["created"],
                      agent=row["agent"], model=row["model"], source=row["source"],
                      values=json.loads(row["outside"]), parallel=bool(row["parallel"]))
            cache: dict = {}
            keys: list[str] = []
            for s in self._db.execute("SELECT * FROM steps WHERE run_id=? ORDER BY n", (run_id,)):
                keys = keys[:s["extends"]] + json.loads(s["messages"])
                run.steps.append(Step(
                    messages=[self._blob(k, cache) for k in keys], tools=self._blob(s["tools"], cache),
                    response=self._blob(s["response"], cache),
                    results=[ToolResult(*r) for r in json.loads(s["results"])],
                    ms=s["ms"], tokens=s["tokens"], replayed=bool(s["replayed"])))
            return run

    def list(self, status: str | None = None, verdict: str | None = None,
             limit: int = 50, offset: int = 0, search: str | None = None) -> list[dict]:
        where, args = [], []
        if status:
            where.append("r.status=?")
            args.append(status)
        if verdict == "none":
            where.append("d.verdict IS NULL AND r.status='failed'")
        elif verdict:
            where.append("d.verdict=?")
            args.append(verdict)
        if search and search.strip():  # last, so that it only reads what the other conditions leave
            where.append("found(r.task, r.reason, r.id, ?)")
            args.append(search.strip())
        clause = "WHERE " + " AND ".join(where) if where else ""
        with self._lock:
            rows = self._db.execute(
                f"""SELECT r.*, d.verdict, d.step AS broken_step,
                           EXISTS(SELECT 1 FROM lessons l WHERE l.run_id=r.id) AS saved
                    FROM runs r LEFT JOIN diagnoses d ON d.run_id=r.id {clause}
                    ORDER BY r.created DESC LIMIT ? OFFSET ?""", (*args, limit, offset)).fetchall()
        return [{**dict(r), "task": json.loads(r["task"]), "output": json.loads(r["output"])} for r in rows]

    def summary(self) -> dict:
        with self._lock:
            status = dict(self._db.execute("SELECT status, COUNT(*) FROM runs GROUP BY status").fetchall())
            verdicts = dict(self._db.execute("SELECT verdict, COUNT(*) FROM diagnoses GROUP BY verdict").fetchall())
            lessons = self._db.execute("SELECT COUNT(*) FROM lessons").fetchone()[0]
            unsaved = self._db.execute("SELECT COUNT(*) FROM diagnoses d WHERE verdict='confirmed' "
                                       "AND NOT EXISTS(SELECT 1 FROM lessons l WHERE l.run_id=d.run_id)").fetchone()[0]
            waiting = self._db.execute("SELECT COUNT(*) FROM runs r WHERE status='failed' "
                                       "AND NOT EXISTS(SELECT 1 FROM diagnoses d WHERE d.run_id=r.id)").fetchone()[0]
        return {"runs": sum(status.values()), "status": status, "verdicts": verdicts, "lessons": lessons,
                "unsaved": unsaved, "waiting": waiting}

    def save_diagnosis(self, diagnosis: Diagnosis) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO diagnoses VALUES(?,?,?,?,?)",
                             (diagnosis.run_id, time.time(), diagnosis.verdict, diagnosis.step,
                              dump(diagnosis.to_dict())))

    def diagnosis(self, run_id: str) -> Diagnosis | None:
        with self._lock:
            row = self._db.execute("SELECT body FROM diagnoses WHERE run_id=?", (run_id,)).fetchone()
        return Diagnosis.from_dict(json.loads(row["body"])) if row else None

    def save_lesson(self, lesson: dict) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO lessons VALUES(?,?,?,?)",
                             (lesson["run_id"], lesson["step"], time.time(), dump(lesson)))

    def delete_lesson(self, run_id: str, step: int) -> None:
        with self._lock, self._db:
            self._db.execute("DELETE FROM lessons WHERE run_id=? AND step=?", (run_id, step))

    def lesson_steps(self, run_id: str) -> list[int]:
        with self._lock:
            return [r["step"] for r in self._db.execute("SELECT step FROM lessons WHERE run_id=? ORDER BY step", (run_id,))]

    def lessons(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT body FROM lessons ORDER BY created").fetchall()
        return [json.loads(r["body"]) for r in rows]

    def save_rules(self, proofs: list[dict]) -> None:
        """Replace the learned rules, rejected ones included, so the page can show why."""
        with self._lock, self._db:
            self._db.execute("DELETE FROM rules")
            self._db.executemany("INSERT INTO rules(body) VALUES(?)", [(dump(p),) for p in proofs])

    def rules(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT body FROM rules ORDER BY n").fetchall()
        return [json.loads(r["body"]) for r in rows]

    def save_comparison(self, comparison: dict) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO comparisons(created, body) VALUES(?,?)", (time.time(), dump(comparison)))

    def comparisons(self) -> list[dict]:
        """Newest first."""
        with self._lock:
            rows = self._db.execute("SELECT created, body FROM comparisons ORDER BY n DESC LIMIT 100").fetchall()
        return [{**json.loads(r["body"]), "created": r["created"]} for r in rows]
