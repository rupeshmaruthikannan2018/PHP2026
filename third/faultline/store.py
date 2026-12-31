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
from .stats import wilson
from .trace import FAILED, PASSED, UNJUDGED, Run, Step, ToolResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS blobs(hash TEXT PRIMARY KEY, body BLOB) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS runs(
  id TEXT PRIMARY KEY, created REAL, agent TEXT, model TEXT, status TEXT, reason TEXT,
  source TEXT, steps INTEGER, task TEXT, output TEXT, outside TEXT DEFAULT '[]',
  parallel INTEGER DEFAULT 0, made TEXT DEFAULT '{}');
CREATE INDEX IF NOT EXISTS runs_by_time ON runs(created DESC);
CREATE INDEX IF NOT EXISTS runs_by_status ON runs(status, created DESC);
CREATE TABLE IF NOT EXISTS steps(
  run_id TEXT, n INTEGER, extends INTEGER, messages TEXT, tools TEXT, response TEXT,
  results TEXT, ms INTEGER, tokens INTEGER, replayed INTEGER, tokens_in INTEGER DEFAULT 0, PRIMARY KEY(run_id, n)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS diagnoses(
  run_id TEXT PRIMARY KEY, created REAL, verdict TEXT, step INTEGER, body TEXT);
CREATE INDEX IF NOT EXISTS diagnoses_by_verdict ON diagnoses(verdict);
CREATE TABLE IF NOT EXISTS lessons(
  run_id TEXT, step INTEGER, created REAL, body TEXT, PRIMARY KEY(run_id, step));
CREATE TABLE IF NOT EXISTS rules(n INTEGER PRIMARY KEY, body TEXT);
CREATE TABLE IF NOT EXISTS rulebooks(n INTEGER PRIMARY KEY, created REAL, state TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS datasets(name TEXT, version INTEGER, created REAL, body TEXT, PRIMARY KEY(name, version));
CREATE TABLE IF NOT EXISTS dataset_uses(name TEXT, created REAL);
CREATE TABLE IF NOT EXISTS comparisons(n INTEGER PRIMARY KEY, created REAL, body TEXT);
CREATE TABLE IF NOT EXISTS marks(run_id TEXT PRIMARY KEY, created REAL, verdict TEXT, note TEXT, tags TEXT);
CREATE TABLE IF NOT EXISTS judgements(run_id TEXT PRIMARY KEY, created REAL, verdict TEXT, reason TEXT);
CREATE TABLE IF NOT EXISTS prices(model TEXT PRIMARY KEY, read REAL, write REAL, currency TEXT);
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


def _found(task: str, reason: str, run_id: str, note: str | None, tags: str | None, search: str) -> bool:
    """Whether every word of a search is in what the list shows of a run, or it is the run's id."""
    shown = f"{title(json.loads(task))} {reason} {note or ''} {' '.join(json.loads(tags or '[]'))}".casefold()
    return search == run_id or all(word in shown for word in search.casefold().split())


class Store:
    def __init__(self, path: str | Path = "faultline.db"):
        self.path = str(path)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.create_function("found", 6, _found, deterministic=True)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(SCHEMA)
        for table, name, kind in (("runs", "outside", "TEXT DEFAULT '[]'"), ("runs", "parallel", "INTEGER DEFAULT 0"), ("runs", "made", "TEXT DEFAULT '{}'"),
                                  ("steps", "tokens_in", "INTEGER DEFAULT 0")):
            if name not in {c["name"] for c in self._db.execute(f"PRAGMA table_info({table})")}:  # made by an older version
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")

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
                         len(run.steps), dump(run.task), dump(run.output), dump(run.values), int(run.parallel), dump(run.made)))
            previous: list[str] = []
            for n, step in enumerate(run.steps):
                keys = [self._put(m, blobs) for m in step.messages]
                shared = len(previous) if keys[:len(previous)] == previous else 0
                steps.append((run.id, n, shared, json.dumps(keys[shared:]), self._put(step.tools, blobs),
                              self._put(step.response, blobs),
                              dump([[r.name, r.args, r.result, r.error] for r in step.results]),
                              step.ms, step.tokens, int(step.replayed), step.tokens_in))
                previous = keys
        packed = [(k, zlib.compress(v, 3)) for k, v in blobs.items()]
        with self._lock, self._db:
            self._db.executemany("INSERT OR IGNORE INTO blobs VALUES(?,?)", packed)
            for run in runs:
                self._db.execute("DELETE FROM steps WHERE run_id=?", (run.id,))
            self._db.executemany("INSERT OR REPLACE INTO runs(id,created,agent,model,status,reason,source,steps,task,output,outside,parallel,made) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            self._db.executemany("INSERT INTO steps(run_id,n,extends,messages,tools,response,results,ms,tokens,replayed,tokens_in) VALUES(?,?,?,?,?,?,?,?,?,?,?)", steps)
            for run in runs:
                if run.source != "recorded" and any((s or {}).get("verdict") for s in self.said(run.id).values()):
                    self._settle(run.id)  # saved again as it grows: keep what was said about it

    def prune(self, days: float, also_failed: bool = False, dry_run: bool = False) -> int:
        """Remove runs older than this. What a person marked, what is proven and what became a test stays."""
        where = "" if also_failed else " AND r.status<>'failed'"
        with self._lock, self._db:
            old = [r["id"] for r in self._db.execute(
                f"""SELECT r.id FROM runs r WHERE r.created<?{where} AND NOT EXISTS(SELECT 1 FROM marks m WHERE m.run_id=r.id)
                    AND NOT EXISTS(SELECT 1 FROM lessons l WHERE l.run_id=r.id)
                    AND NOT EXISTS(SELECT 1 FROM diagnoses d WHERE d.run_id=r.id AND d.verdict='confirmed')""", (time.time() - days * 86400,))]
            if dry_run or not old:
                return len(old)
            for table, column in (("steps", "run_id"), ("diagnoses", "run_id"), ("judgements", "run_id"), ("runs", "id")):
                self._db.executemany(f"DELETE FROM {table} WHERE {column}=?", [(i,) for i in old])
            used: set[str] = set()
            for s in self._db.execute("SELECT messages, tools, response FROM steps"):
                used.update(json.loads(s["messages"]), (s["tools"], s["response"]))
            self._db.executemany("DELETE FROM blobs WHERE hash=?", [(b["hash"],) for b in self._db.execute("SELECT hash FROM blobs").fetchall() if b["hash"] not in used])
        with self._lock:
            self._db.execute("VACUUM")
        return len(old)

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
                      values=json.loads(row["outside"]), parallel=bool(row["parallel"]), made=json.loads(row["made"] or "{}"))
            cache: dict = {}
            keys: list[str] = []
            for s in self._db.execute("SELECT * FROM steps WHERE run_id=? ORDER BY n", (run_id,)):
                keys = keys[:s["extends"]] + json.loads(s["messages"])
                run.steps.append(Step(
                    messages=[self._blob(k, cache) for k in keys], tools=self._blob(s["tools"], cache),
                    response=self._blob(s["response"], cache),
                    results=[ToolResult(*r) for r in json.loads(s["results"])],
                    ms=s["ms"], tokens=s["tokens"], replayed=bool(s["replayed"]), tokens_in=s["tokens_in"] or 0))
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
            where.append("found(r.task, r.reason, r.id, m.note, m.tags, ?)")
            args.append(search.strip())
        clause = "WHERE " + " AND ".join(where) if where else ""
        with self._lock:
            rows = self._db.execute(
                f"""SELECT r.*, d.verdict, d.step AS broken_step, m.verdict AS mark, m.tags,
                           EXISTS(SELECT 1 FROM lessons l WHERE l.run_id=r.id) AS saved
                    FROM runs r LEFT JOIN diagnoses d ON d.run_id=r.id
                    LEFT JOIN marks m ON m.run_id=r.id {clause}
                    ORDER BY r.created DESC LIMIT ? OFFSET ?""", (*args, limit, offset)).fetchall()
        return [{**dict(r), "task": json.loads(r["task"]), "output": json.loads(r["output"]), "tags": json.loads(r["tags"] or "[]")} for r in rows]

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

    def save_rulebook(self, book: dict, number: int | None = None) -> int:
        """Add a version of the rules, or change what is known about one."""
        body = dump({k: v for k, v in book.items() if k not in ("number", "created")})
        with self._lock, self._db:
            if number is None:
                return self._db.execute("INSERT INTO rulebooks(created, state, body) VALUES(?,?,?)", (time.time(), book["state"], body)).lastrowid
            self._db.execute("UPDATE rulebooks SET state=?, body=? WHERE n=?", (book["state"], body, number))
            return number

    def rulebooks(self, where: str = "1", *args) -> list[dict]:
        """Newest first."""
        with self._lock:
            rows = self._db.execute(f"SELECT * FROM rulebooks WHERE {where} ORDER BY n DESC", args).fetchall()
        return [{**json.loads(r["body"]), "number": r["n"], "created": r["created"]} for r in rows]

    def rulebook(self, number: int) -> dict | None:
        return next(iter(self.rulebooks("n=?", number)), None)

    def approved_rulebook(self) -> dict | None:
        return next(iter(self.rulebooks("state='approved'")), None)

    # --- collections of tasks

    def save_dataset(self, name: str, version: int, tasks: list) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO datasets VALUES(?,?,?,?)", (name, version, time.time(), dump(tasks)))

    def dataset_versions(self, name: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM datasets WHERE name=? ORDER BY version", (name,)).fetchall()
        return [{"name": name, "version": r["version"], "created": r["created"], "tasks": json.loads(r["body"])} for r in rows]

    def dataset(self, name: str, version: int | None = None) -> dict | None:
        found = [v for v in self.dataset_versions(name) if version in (None, v["version"])]
        return found[-1] if found else None

    def datasets(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(
                "SELECT name, MAX(version) AS version, (SELECT COUNT(*) FROM dataset_uses u WHERE u.name=d.name) AS uses FROM datasets d GROUP BY name ORDER BY name")]

    def count_use(self, name: str) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO dataset_uses VALUES(?,?)", (name, time.time()))

    # --- what people and the judge say about runs

    def mark(self, run_id: str, verdict: str | None = None, note: str = "", tags: list[str] = ()) -> None:
        """A person's word on a run: right, wrong or nothing yet, with a note and tags."""
        if verdict not in (None, PASSED, FAILED):
            raise ValueError("mark a run as passed or failed")
        tags = list(dict.fromkeys(t.strip() for t in tags if t.strip()))
        with self._lock, self._db:
            if verdict is None and not note.strip() and not tags:
                self._db.execute("DELETE FROM marks WHERE run_id=?", (run_id,))
            else:
                self._db.execute("INSERT OR REPLACE INTO marks VALUES(?,?,?,?,?)", (run_id, time.time(), verdict, note.strip(), dump(tags)))
            self._settle(run_id)

    def judgement(self, run_id: str, verdict: str, reason: str) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO judgements VALUES(?,?,?,?)", (run_id, time.time(), verdict, reason))
            self._settle(run_id)

    def _settle(self, run_id: str) -> None:
        """A run captured from outside has no check of its own. A person decides, otherwise the judge."""
        said = self.said(run_id)
        if (self._db.execute("SELECT source FROM runs WHERE id=?", (run_id,)).fetchone() or {"source": "recorded"})["source"] == "recorded":
            return
        person, judge = said["mark"], said["judge"]
        verdict = (person or {}).get("verdict") or (judge or {}).get("verdict") or UNJUDGED
        reason = person["note"] or "marked by a person" if person and person["verdict"] else judge["reason"] if judge else ""
        self._db.execute("UPDATE runs SET status=?, reason=? WHERE id=?", (verdict, reason, run_id))

    def said(self, run_id: str) -> dict:
        with self._lock:
            mark = self._db.execute("SELECT * FROM marks WHERE run_id=?", (run_id,)).fetchone()
            judge = self._db.execute("SELECT * FROM judgements WHERE run_id=?", (run_id,)).fetchone()
        return {"mark": mark and {"verdict": mark["verdict"], "note": mark["note"], "tags": json.loads(mark["tags"])},
                "judge": judge and {"verdict": judge["verdict"], "reason": judge["reason"]}}

    def known(self, limit: int = 50) -> list[tuple[str, bool]]:
        """Runs whose outcome is certain, the newest first: marked by a person, or decided by the agent's own check."""
        with self._lock:
            rows = self._db.execute(
                """SELECT r.id, COALESCE(m.verdict, r.status) AS verdict FROM runs r LEFT JOIN marks m ON m.run_id=r.id
                   WHERE m.verdict IS NOT NULL OR (r.source='recorded' AND r.status IN ('passed','failed'))
                   ORDER BY m.verdict IS NULL, r.created DESC LIMIT ?""", (limit,)).fetchall()
        return [(r["id"], r["verdict"] == PASSED) for r in rows]

    # --- cost, time and reliability

    def set_price(self, model: str, price: tuple[float, float, str]) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO prices VALUES(?,?,?,?)", (model, *price))

    def prices(self) -> dict[str, tuple[float, float, str]]:
        with self._lock:
            return {r["model"]: (r["read"], r["write"], r["currency"]) for r in self._db.execute("SELECT * FROM prices")}

    def overview(self, limit: int = 2000) -> dict:
        """How each agent does, what it costs, which tools fail, and how reliably repeated tasks are solved."""
        prices = self.prices()
        with self._lock:
            runs = self._db.execute(
                "SELECT id, created, agent, model, status, source, steps, task FROM runs ORDER BY created DESC LIMIT ?", (limit,)).fetchall()
            total = self._db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]
            steps: dict[str, list] = {r["id"]: [] for r in runs}
            for run_id in steps:
                steps[run_id] = self._db.execute("SELECT ms, tokens, tokens_in, results FROM steps WHERE run_id=?", (run_id,)).fetchall()
            wrong = {r["run_id"]: r["step"] for r in self._db.execute("SELECT run_id, step FROM diagnoses WHERE verdict='confirmed'")}
            checked = self._db.execute(
                "SELECT COUNT(*), COALESCE(SUM(m.verdict<>r.status), 0) FROM marks m JOIN runs r ON r.id=m.run_id "
                "WHERE m.verdict IS NOT NULL AND r.source='recorded'").fetchone()
        agents: dict[tuple, dict] = {}
        tools: dict[str, dict] = {}
        tasks: dict[tuple, list[bool]] = {}
        days: dict[tuple, list[int]] = {}
        for run in runs:
            key, passed = (run["agent"], run["model"]), run["status"] == PASSED
            row = agents.setdefault(key, {"passed": 0, "judged": 0, "runs": 0, "steps": [], "seconds": [], "tokens": [], "cost": 0.0, "judged_cost": 0.0})
            mine = steps[run["id"]]
            row["runs"] += 1
            row["steps"].append(run["steps"])
            row["seconds"].append(sum(s["ms"] for s in mine) / 1000)
            row["tokens"].append(sum(s["tokens"] + (s["tokens_in"] or 0) for s in mine))
            if price := prices.get(run["model"]):
                cost = sum((s["tokens_in"] or 0) * price[0] + s["tokens"] * price[1] for s in mine) / 1e6
                row["cost"] += cost
                row["judged_cost"] += cost * (run["status"] in (PASSED, FAILED))
            if run["status"] in (PASSED, FAILED):
                row["passed"] += passed
                row["judged"] += 1
                tasks.setdefault((*key, run["task"]), []).append(passed)
                day = days.setdefault((*key, time.strftime("%Y-%m-%d", time.localtime(run["created"]))), [0, 0])
                day[0] += passed
                day[1] += 1
            for n, step in enumerate(mine):
                for name, _, _, error in json.loads(step["results"]):
                    tool = tools.setdefault(name, {"calls": 0, "errors": 0, "broke": 0})
                    tool["calls"] += 1
                    tool["errors"] += bool(error)
                    tool["broke"] += wrong.get(run["id"]) == n
        middle = lambda values: sorted(values)[len(values) // 2]
        slow = lambda values: sorted(values)[min(len(values) - 1, int(0.95 * len(values)))]
        out = []
        for (agent, model), row in sorted(agents.items(), key=lambda a: -a[1]["runs"]):
            repeats = [t for k, t in tasks.items() if k[:2] == (agent, model) and len(t) > 1]
            price = prices.get(model)
            out.append({"agent": agent, "model": model, "runs": row["runs"], "judged": row["judged"], "passed": row["passed"],
                        "likely": wilson(row["passed"], row["judged"]), "steps": middle(row["steps"]), "seconds": middle(row["seconds"]),
                        "slow": slow(row["seconds"]), "tokens": middle(row["tokens"]),
                        "cost": row["cost"] / row["runs"] if price else None, "currency": price[2] if price else "",
                        "cost_per_pass": row["judged_cost"] / row["passed"] if price and row["passed"] else None,
                        "repeated": len(repeats), "always": sum(all(t) for t in repeats), "never": sum(not any(t) for t in repeats),
                        "days": [{"day": k[2], "passed": v[0], "runs": v[1]} for k, v in sorted(days.items()) if k[:2] == (agent, model)]})
        return {"runs": len(runs), "total": total, "agents": out, "marked": checked[0], "check_wrong": checked[1],
                "tools": [{"name": k, **v} for k, v in sorted(tools.items(), key=lambda t: (-t[1]["errors"], -t[1]["broke"], -t[1]["calls"]))]}

    def save_comparison(self, comparison: dict) -> None:
        with self._lock, self._db:
            self._db.execute("INSERT INTO comparisons(created, body) VALUES(?,?)", (time.time(), dump(comparison)))

    def comparisons(self) -> list[dict]:
        """Newest first."""
        with self._lock:
            rows = self._db.execute("SELECT created, body FROM comparisons ORDER BY n DESC LIMIT 100").fetchall()
        return [{**json.loads(r["body"]), "created": r["created"]} for r in rows]
