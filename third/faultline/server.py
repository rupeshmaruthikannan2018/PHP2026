"""The local web page and its small JSON API. Listens on this computer only."""
from __future__ import annotations

import json
import os
import sys
import threading
import uuid
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .diagnose import EXPLAIN, Settings, diagnose, try_fix
from . import rulebook
from .lessons import FORMATS, make_lesson, run_lesson, to_jsonl, training_rows
from .rules import learn, patterns
from .datasets import LockedTask, locked
from .stats import wilson
from .store import Store, title
from .trace import describe, mark, text_of

PAGE = Path(__file__).with_name("ui.html")
MAX_BODY = 1_000_000


def run_view(store: Store, run_id: str) -> dict | None:
    """What the page shows for one run: only what each step added, not every request in full."""
    run = store.get(run_id)
    if run is None:
        return None
    diagnosis = store.diagnosis(run_id)
    steps, seen = [], 0
    for step in run.steps:
        added = [{"role": m["role"], "content": text_of(m)} for m in step.messages[seen:] if m.get("role") in ("system", "user")]
        seen = len(step.messages)
        steps.append({"added": added, "says": text_of(step.response), "does": describe(step.response),
                      "calls": step.response.get("tool_calls") or [],
                      "results": [{"name": r.name, "result": r.result, "error": r.error} for r in step.results],
                      "ms": step.ms, "tokens": step.tokens, "tokens_in": step.tokens_in})
    price = store.prices().get(run.model)
    view = {"id": run.id, "agent": run.agent, "model": run.model, "status": run.status, "reason": run.reason,
            "created": run.created, "source": run.source, "seconds": run.seconds, "cost": price and run.cost(price), "currency": price and price[2],
            **store.said(run_id), "steps": steps, "diagnosis": None, "made": run.made,
            "saved": store.lesson_steps(run_id),
            "tools": list(dict.fromkeys(t["function"]["name"] for s in run.steps for t in s.tools or [] if "name" in t.get("function", {})))}
    if diagnosis:
        view["diagnosis"] = diagnosis.to_dict()
        view["diagnosis"]["cost"] = price and (diagnosis.tokens_in * price[0] + diagnosis.tokens * price[1]) / 1e6
        for shown, proof in zip(view["diagnosis"]["proofs"], diagnosis.proofs):
            shown["does"] = describe(proof.fix)
            shown["fixed_likely"], shown["kept_likely"] = wilson(proof.fixed_passes, proof.fixed_runs), wilson(proof.kept_passes, proof.kept_runs)
            del shown["repaired"]
    return view


def runs_view(store: Store, **query) -> list[dict]:
    keep = ("id", "status", "reason", "created", "steps", "verdict", "broken_step", "saved", "agent", "model", "mark", "tags")
    return [{**{k: r[k] for k in keep}, "title": title(r["task"])} for r in store.list(**query)]


def lessons_view(store: Store) -> list[dict]:
    return [{"run_id": l["run_id"], "step": l["step"], "reason": l["reason"], "good": describe(l["good"]),
             "bad": describe(l["bad"]), "evidence": l["evidence"]} for l in store.lessons()]


def rules_view(store: Store) -> dict:
    books = [{**{k: b.get(k) for k in ("number", "created", "state", "agent", "trials", "until", "history")},
              "rules": [r.text for r in rulebook.rules_of(b)], "ready": any(rulebook.helped(t) for t in b["trials"])} for b in store.rulebooks()]
    return {"patterns": patterns(store.lessons()), "rules": store.rules(), "books": books}


def static_page(store: Store, count: int = 200) -> str:
    """The same page with its data inside, to open or share without a server."""
    rows = runs_view(store, limit=count)
    data = {"summary": store.summary(), "runs": rows, "lessons": lessons_view(store), "explain": EXPLAIN, "rules": rules_view(store),
            "details": {r["id"]: run_view(store, r["id"]) for r in rows}, "comparisons": store.comparisons(), "overview": store.overview(),
            "exports": {f: to_jsonl(training_rows(store.lessons(), f)) for f in FORMATS}}
    text = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return PAGE.read_text(encoding="utf-8").replace("/*DATA*/null", text)


class App:
    def __init__(self, store: Store, harness=None, model=None, helper=None, workers: int = 8):
        self.store, self.harness, self.model, self.helper = store, harness, model, helper
        self.settings = Settings(workers=workers)
        self.jobs: dict[str, dict] = {}
        self._busy = threading.Lock()

    @property
    def can_replay(self) -> bool:
        return self.harness is not None and self.model is not None

    def start(self, work, what: str = "Replaying") -> dict:
        """Jobs run one at a time: they share the model. ``work`` is given the job, to report progress and to see a stop."""
        job_id = uuid.uuid4().hex[:8]
        job = self.jobs[job_id] = {"id": job_id, "state": "waiting", "what": what}

        def run():
            with self._busy:
                job["state"] = "running"
                try:
                    job["result"], job["state"] = work(job), "done"
                except Exception as err:
                    job["error"], job["state"] = str(err), "failed"

        threading.Thread(target=run, daemon=True).start()
        return job

    def diagnose(self, run_id: str):
        run = self.store.get(run_id)
        if mark(run.task) in locked(self.store):
            raise LockedTask("this task is set aside for tests in a dataset, so nothing may be learned from it")
        result = diagnose(self.harness, run, self.model, self.settings, self.helper)
        self.store.save_diagnosis(result)
        return result.verdict

    @property
    def active(self) -> dict | None:
        return next((j for j in list(self.jobs.values()) if j["state"] in ("waiting", "running")), None)

    def diagnose_waiting(self, job: dict, count: int) -> dict:
        """Look into failures nobody has looked into yet, one after the other, and keep what is proven."""
        aside = locked(self.store)
        rows = [r for r in self.store.list(verdict="none", limit=count + len(aside)) if mark(r["task"]) not in aside][:count]
        done = proven = 0
        for row in rows:
            job["done"], job["total"] = done, len(rows)
            if job.get("stop"):
                break
            if self.diagnose(row["id"]) == "confirmed":
                proven += 1
                self.save(row["id"])
            done += 1
        return {"looked": done, "proven": proven}

    def save_all(self) -> int:
        """Save every proven cause that is not saved yet."""
        saved = {l["run_id"] for l in self.store.lessons()}
        rows = [r for r in self.store.list(verdict="confirmed", limit=1_000_000) if r["id"] not in saved]
        for row in rows:
            self.save(row["id"])
        return len(rows)

    def try_fix(self, run_id: str, step: int, fix: dict):
        run = self.store.get(run_id)
        proof = try_fix(self.harness, run, self.model, step, fix, self.settings)
        diagnosis = self.store.diagnosis(run_id)
        if diagnosis is None:
            raise ValueError("find the failing step first")
        diagnosis.proofs.append(proof)
        if proof.confirmed and not diagnosis.confirmed:
            diagnosis.verdict, diagnosis.step = "confirmed", step
        self.store.save_diagnosis(diagnosis)
        return {"confirmed": proof.confirmed, "fixed": [proof.fixed_passes, proof.fixed_runs],
                "kept": [proof.kept_passes, proof.kept_runs]}

    def save(self, run_id: str, index: int | None = None):
        diagnosis = self.store.diagnosis(run_id)
        if index is None:
            index = next(i for i, p in enumerate(diagnosis.proofs) if p.confirmed)
        self.store.save_lesson(make_lesson(self.store.get(run_id), diagnosis.proofs[index]))

    def test_lessons(self):
        return [run_lesson(l, self.harness, self.model, workers=self.settings.workers) for l in self.store.lessons()]


def _fix_message(body: dict) -> dict:
    if body.get("tool"):
        args = body.get("arguments", {})
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call_0", "type": "function", "function": {"name": str(body["tool"]), "arguments": json.dumps(args)}}]}
    if not str(body.get("text", "")).strip():
        raise ValueError("say what the agent should have done")
    return {"role": "assistant", "content": str(body["text"])}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code: int, body, kind: str = "application/json", name: str | None = None):
            data = (body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)).encode(errors="replace")
            self.send_response(code)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if name:
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.end_headers()
            self.wfile.write(data)

        def _local(self) -> bool:
            """Refuse other sites: a page elsewhere must not read runs or start replays."""
            port = self.server.server_address[1]
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
            origin = self.headers.get("Origin")
            if self.headers.get("Host") in allowed and (origin is None or urlparse(origin).netloc in allowed):
                return True
            self._send(403, {"error": "this page only answers on this computer"})
            return False

        def do_GET(self):
            if not self._local():
                return
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            parts = [p for p in url.path.split("/") if p]
            if not parts:
                return self._send(200, PAGE.read_text(encoding="utf-8"), "text/html")
            if parts == ["api", "summary"]:
                return self._send(200, {**app.store.summary(), "explain": EXPLAIN, "can_replay": app.can_replay, "job": app.active})
            if parts == ["api", "runs"]:
                try:
                    limit, offset = min(int(query.get("limit", 50)), 200), max(int(query.get("offset", 0)), 0)
                except ValueError:
                    return self._send(400, {"error": "limit and offset must be numbers"})
                return self._send(200, runs_view(app.store, status=query.get("status"), verdict=query.get("verdict"),
                                                 limit=limit, offset=offset, search=query.get("q")))
            if parts[:2] == ["api", "runs"] and len(parts) == 3:
                view = run_view(app.store, parts[2])
                return self._send(200 if view else 404, view or {"error": "no such run"})
            if parts[:2] == ["api", "jobs"] and len(parts) == 3:
                job = app.jobs.get(parts[2])
                return self._send(200 if job else 404, job or {"error": "no such job"})
            if parts == ["api", "lessons"]:
                return self._send(200, lessons_view(app.store))
            if parts == ["api", "rules"]:
                return self._send(200, rules_view(app.store))
            if parts == ["api", "overview"]:
                return self._send(200, app.store.overview())
            if parts == ["api", "comparisons"]:
                return self._send(200, app.store.comparisons())
            if parts == ["api", "export"] and query.get("format", "repaired") in FORMATS:
                fmt = query.get("format", "repaired")
                return self._send(200, to_jsonl(training_rows(app.store.lessons(), fmt)),
                                  "application/x-ndjson", f"faultline-{fmt}.jsonl")
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._local():
                return
            size = int(self.headers.get("Content-Length") or 0)
            if size > MAX_BODY or not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._send(400, {"error": "send JSON"})
            try:
                body = json.loads(self.rfile.read(size) or b"{}")
                parts = [p for p in urlparse(self.path).path.split("/") if p]
                if parts == ["api", "lessons", "test"]:
                    return self._replay(lambda job: app.test_lessons(), "Running every test 10 times")
                if parts == ["api", "lessons", "save-all"]:
                    return self._send(200, {"saved": app.save_all()})
                if parts == ["api", "diagnose"]:
                    count = min(max(int(body.get("count", 20)), 1), 1000)
                    return self._replay(lambda job: app.diagnose_waiting(job, count), "Looking into failures")
                if parts[:2] == ["api", "jobs"] and len(parts) == 4 and parts[3] == "stop" and parts[2] in app.jobs:
                    app.jobs[parts[2]]["stop"] = True
                    return self._send(200, {"ok": True})
                if parts[:2] == ["api", "rulebook"] and len(parts) == 3:
                    if parts[2] == "undo":
                        rulebook.undo(app.store)
                    else:
                        rulebook.approve(app.store, int(parts[2]), anyway=str(body.get("anyway") or ""))
                    return self._send(200, {"ok": True})
                if parts == ["api", "rules", "learn"]:
                    return self._replay(lambda job: len(learn(app.harness, app.model, app.store, app.settings.workers)), "Trying out rules")
                if parts[:2] == ["api", "runs"] and len(parts) == 4:
                    run_id, action = parts[2], parts[3]
                    if app.store.get(run_id) is None:
                        return self._send(404, {"error": "no such run"})
                    if action == "diagnose":
                        return self._replay(lambda job: app.diagnose(run_id), "Looking for the failing step")
                    if action == "try":
                        fix, step = _fix_message(body), int(body["step"])
                        return self._replay(lambda job: app.try_fix(run_id, step, fix), "Testing your decision")
                    if action == "save":
                        app.save(run_id, int(body["proof"]))
                        return self._send(200, {"ok": True})
                    if action == "mark":
                        app.store.mark(run_id, body.get("verdict"), str(body.get("note") or ""), [str(t) for t in body.get("tags") or []])
                        return self._send(200, {"ok": True})
                    if action == "forget":
                        app.store.delete_lesson(run_id, int(body["step"]))
                        return self._send(200, {"ok": True})
                self._send(404, {"error": "not found"})
            except (ValueError, KeyError, IndexError, TypeError, AttributeError) as err:
                self._send(400, {"error": str(err)})

        def _replay(self, work, what: str):
            if not app.can_replay:
                return self._send(409, {"error": "start the page with an agent and a model to replay runs; `faultline init` sets that up"})
            self._send(202, app.start(work, what))

    return Handler


def _has_browser() -> bool:
    """Only a person at a screen wants a window opened. A server over SSH or a build machine does not."""
    screen = sys.platform in ("win32", "darwin") or os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    return bool(sys.stdout.isatty() and screen)


def serve(store: Store, harness=None, model=None, helper=None, port: int = 8321, workers: int = 8, open_page: bool = False) -> None:
    handler = make_handler(App(store, harness, model, helper, workers))
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    except OSError:  # most likely another Faultline page is still open there
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        print(f"Port {port} is taken, so another one is used.")
    address = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"Faultline is on {address}", flush=True)
    if open_page and _has_browser():
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
