"""Local dashboard. Binds to this computer only and needs the token printed at start."""

import json
import secrets
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import bundle, drills, verify
from .consent import is_revoked
from .coordinator import TrainingError

PAGE = Path(__file__).parent / "static" / "index.html"
CSP = ("default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
       "connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; "
       "frame-ancestors 'none'")


class NotFound(Exception):
    pass


class Dashboard:
    """Read and change one run. Calls are serialised, since a run has one writer."""

    def __init__(self, runs):
        self.runs = runs
        self.lock = threading.RLock()

    def state(self, name):
        run = self.runs[name]
        co, contract = run.coordinator, run.coordinator.contract
        head, bits = run.manager.latest()
        blockers, lineage = co.blockers(), co.lineage()
        served = co.store.get("served", "models", {})
        shards = []
        for s in range(contract["training"]["shards"]):
            bad = set(blockers.get(str(s), []))
            shards.append({
                "shard": s, "retired": s not in lineage,
                "inUse": str(s) in served and not bad, "steps": co.steps_run(s),
                "cells": [{"round": r, "gen": e["gen"], "bad": r in bad,
                           "people": sum(len(p.leaves(bundle.step_key(e))) for p in run.providers)}
                          for r, e in sorted(lineage.get(s, {}).items())]})
        intake = {"received": 0, "admitted": 0, "refused": {}, "masked": {}}
        for p in run.providers:
            part = p.store.get("meta", "intake")
            for k in ("received", "admitted"):
                intake[k] += part[k]
            for k in ("refused", "masked"):
                for kind, n in part[k].items():
                    intake[k][kind] = intake[k].get(kind, 0) + n
        artefacts = [a for p in run.providers for a in p.artefacts().values()]
        gone = sum(is_revoked(bits, a["statusIndex"]) for a in artefacts)
        release, live = co.last_release(), co.live_synthetic()
        return {
            "scenario": name, "scenarios": {n: r.spec["title"] for n, r in self.runs.items()},
            "contract": {k: contract[k] for k in (
                "id", "title", "purpose", "features", "label", "privacy", "training", "consent")},
            "consumer": contract["consumer"]["id"], "providers": [p.name for p in run.providers],
            "origin": co.store.get("meta", "origin"), "shards": shards, "intake": intake,
            "consents": {"admitted": len(artefacts), "withdrawn": gone},
            "release": release and {k: release[k] for k in ("index", "at", "auc", "epsilon")},
            "synthetic": {"live": bool(live) and "synthetic" not in blockers,
                          "sample": co.store.get("synthetic", "rows", [])[:5]},
            "blockers": blockers, "epsilon": co.epsilon(), "auditorEpsilon": co.auditor_epsilon(),
            "list": {"seq": head["seq"], "at": head["issuedAt"], "hash": head["listHash"]},
            "log": [{"index": e["index"], "type": e["type"], "at": e["at"],
                     "about": about(e)} for e in co.log if e["type"] != "Round"][-12:][::-1],
            "logLength": len(co.log),
        }

    def batch(self, name, shard, round_no):
        run = self.runs[name]
        entry = run.coordinator.lineage().get(shard, {}).get(round_no)
        if entry is None:
            raise NotFound("no such batch in the current model")
        _, bits = run.manager.latest()
        parts = []
        for receipt in entry["receipts"]:
            provider = run.coordinator.providers[receipt["provider"]]
            people = []
            for leaf in provider.leaves(bundle.step_key(entry)):
                a = provider.artefacts()[leaf["unit"]]
                people.append({"consentId": leaf["consentId"], "expiresAt":
                               a["permission"]["expiresAt"],
                               "withdrawn": is_revoked(bits, a["statusIndex"])})
            parts.append({"receipt": receipt, "people": people})
        return {"shard": shard, "round": round_no, "gen": entry["gen"], "index": entry["index"],
                "at": entry["at"], "weightsIn": entry["weightsIn"],
                "weightsOut": entry["weightsOut"], "parts": parts}

    def recompute(self, name, shard, round_no):
        run = self.runs[name]
        entry = run.coordinator.lineage().get(shard, {}).get(round_no)
        if entry is None:
            raise NotFound("no such batch in the current model")
        before = run.coordinator.weights(shard, round_no - 1)
        return {r["provider"]: run.coordinator.providers[r["provider"]].recompute(r, before)
                for r in entry["receipts"]}

    def consents(self, name, query, only):
        run = self.runs[name]
        _, bits = run.manager.latest()
        out, total = [], 0
        for p in run.providers:
            for a in p.artefacts().values():
                withdrawn = is_revoked(bits, a["statusIndex"])
                if (query and not a["consentId"].startswith(query)) or (only and not withdrawn):
                    continue
                total += 1
                if len(out) < 25:
                    out.append({"consentId": a["consentId"], "provider": p.name,
                                "withdrawn": withdrawn, "expiresAt": a["permission"]["expiresAt"]})
        return {"total": total, "items": out}

    def person(self, name, consent_id):
        run = self.runs[name]
        receipt = bundle.personal_receipt(run.coordinator, run.manager, consent_id)
        if receipt is None:
            raise NotFound("no such consent")
        report = verify.check(receipt, bundle.trust_file(run.coordinator, run.manager))
        return {"receipt": receipt, "check": report.as_dict()}

    def withdraw(self, name, consent_ids):
        run = self.runs[name]
        known = {a["consentId"] for p in run.providers for a in p.artefacts().values()}
        if not consent_ids or not set(consent_ids) <= known:
            raise NotFound("no such consent")
        run.manager.revoke(consent_ids)
        run.coordinator.react()
        return {}

    def withdraw_random(self, name, count):
        run = self.runs[name]
        held = [a["consentId"] for p in run.providers
                for u, a in p.artefacts().items() if p.holds(u)]
        picks = secrets.SystemRandom().sample(held, min(count, len(held)))
        return self.withdraw(name, picks)

    def check(self, name):
        run = self.runs[name]
        report = verify.check(bundle.audit_bundle(run.coordinator, run.manager),
                              bundle.trust_file(run.coordinator, run.manager))
        return {**report.as_dict(), "batches": getattr(report, "batches", 0),
                "traced": getattr(report, "traced", 0)}

    def drill(self, name):
        run = self.runs[name]
        return drills.run(bundle.audit_bundle(run.coordinator, run.manager),
                          bundle.trust_file(run.coordinator, run.manager))

    def export(self, name, what):
        run = self.runs[name]
        if what == "trust.json":
            return json.dumps(bundle.trust_file(run.coordinator, run.manager)).encode()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "audit.json.gz"
            bundle.write(path, bundle.audit_bundle(run.coordinator, run.manager))
            return path.read_bytes()


def about(entry):
    kind = entry["type"]
    if kind == "Release":
        return f"model released, AUC {entry['auc']}, epsilon {entry['epsilon']:.2f}"
    if kind == "Pause":
        return f"part {', '.join(map(str, entry['shards']))} taken out of use after a withdrawal"
    if kind == "Rollback":
        return f"part {entry['shard']} rolled back to step {entry['toRound']}"
    if kind == "Retire":
        return f"part {entry['shard']} dropped, {entry['reason']}"
    return {"Start": "contract accepted", "Synthetic": "synthetic data published",
            "SyntheticWithdrawn": "synthetic data withdrawn",
            "Discard": "step discarded: " + entry.get("reason", "")}.get(kind, kind)


def make_handler(dash, token, port):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "consenttrace", ""

        def log_message(self, *args):
            pass

        def reply(self, status, body, kind="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(status)
            for key, value in {
                    "Content-Type": kind, "Content-Length": str(len(body)),
                    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer", "Content-Security-Policy": CSP}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def handle_call(self, post):
            # The Host check stops other sites from reaching us by DNS rebinding.
            if self.headers.get("Host") not in hosts:
                return self.reply(403, {"error": "wrong host"})
            url = urlsplit(self.path)
            if url.path == "/" and not post:
                return self.reply(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if not secrets.compare_digest(
                    self.headers.get("X-Token", "").encode(), token.encode()):
                return self.reply(401, {"error": "open the link printed in the terminal"})
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            name, call = q.get("run"), (post, url.path)
            if name not in dash.runs:
                return self.reply(404, {"error": "no such run"})
            try:
                body = {}
                if post:
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 <= size <= 100_000:
                        return self.reply(413, {"error": "too large"})
                    body = json.loads(self.rfile.read(size) or b"{}")
                with dash.lock:
                    if call == (False, "/api/state"):
                        out = dash.state(name)
                    elif call == (False, "/api/batch"):
                        out = dash.batch(name, int(q["shard"]), int(q["round"]))
                    elif call == (False, "/api/consents"):
                        out = dash.consents(name, q.get("q", ""), q.get("only") == "withdrawn")
                    elif call == (False, "/api/person"):
                        out = dash.person(name, q["id"])
                    elif call == (False, "/api/export"):
                        return self.reply(200, dash.export(name, q["file"]),
                                          "application/octet-stream")
                    elif call == (True, "/api/withdraw"):
                        out = (dash.withdraw_random(name, min(500, max(1, int(body["random"]))))
                               if "random" in body else dash.withdraw(name, body["ids"]))
                    elif call == (True, "/api/rebuild"):
                        out = dash.runs[name].coordinator.remediate()
                    elif call == (True, "/api/check"):
                        out = dash.check(name)
                    elif call == (True, "/api/drill"):
                        out = dash.drill(name)
                    elif call == (True, "/api/recompute"):
                        out = dash.recompute(name, int(body["shard"]), int(body["round"]))
                    else:
                        return self.reply(404, {"error": "no such page"})
                self.reply(200, out)
            except NotFound as error:
                self.reply(404, {"error": str(error)})
            except TrainingError as error:
                self.reply(409, {"error": str(error)})
            except (KeyError, ValueError, TypeError, AttributeError):
                self.reply(400, {"error": "that request does not make sense"})

        def do_GET(self):
            self.handle_call(False)

        def do_POST(self):
            self.handle_call(True)

    return Handler


def make_server(runs, port, token=None):
    token = token or secrets.token_urlsafe(24)
    server = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    server.RequestHandlerClass = make_handler(Dashboard(runs), token, server.server_address[1])
    return server, f"http://127.0.0.1:{server.server_address[1]}/#{token}"


def serve(runs, port):
    server, url = make_server(runs, port)
    print(f"\nDashboard: {url}\nPress Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
    return 0
