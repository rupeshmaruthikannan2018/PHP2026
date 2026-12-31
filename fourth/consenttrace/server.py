"""Local dashboard. Binds to this computer only and needs the token printed at start."""

import base64
import hashlib
import json
import os
import re
import secrets
import socket
import ssl
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import bundle, compliance, drills, ledger, lineage, standard, verify
from .consent import ConsentError, is_revoked
from .coordinator import Offline, TrainingError
from .notice import TEXT
from .policy import PolicyError
from .privacy import auditor_epsilon
from .project import ProjectError, Upload
from .provider import ProviderError
from .remote import LOOPBACK
from .rights import RightsError
from .scenario import DAY, NotPossible
from .setup import example
from .staff import ROLES, StaffError
from .systems import SystemsError, send
from .words import WORDS

TIDY_SECONDS = 60
MOST_BYTES = 100_000
MOST_FILE_BYTES = 80_000_000  # a chosen file, which only the operator can send
PAGE = Path(__file__).parent / "static" / "index.html"

# What goes into the access log, in the words the dashboard shows.
LOGGED = {
    "/api/person": "opened the record", "/api/receipt": "downloaded the receipt", "/api/standard": "downloaded the consent",
    "/api/batch": "opened a training step", "/api/export": "downloaded the evidence",
    "/api/staff": "gave someone a link", "/api/staff-remove": "removed someone's link",
    "/api/predict": "asked the model", "/api/try": "tried a withdrawal", "/api/rebuild": "rebuilt the model", "/api/link": "made a personal link",
    "/api/system": "connected a system", "/api/system-remove": "removed a system",
    "/api/lawful": "opened a sealed copy", "/api/enrol": "added a person", "/api/renew": "changed the consent",
    "/api/removal": "asked for proof of removal", "/api/request": "sent a request",
    "/api/answer": "answered a request", "/api/breach": "recorded a breach",
    "/api/breach-facts": "completed a breach report", "/api/duty": "marked a notice as sent",
    "/api/add-file": "added people from a file", "/api/links": "made personal links for many people",
    "/api/clear": "checked training data", "/api/clear-file": "checked a training file",
    "/api/model": "registered a model", "/api/model-retire": "took a model out of the list",
    "/api/clearance": "downloaded a training check", "/api/passport": "made a release passport", "/api/catch-up": "brought in later withdrawals",
    "/api/release-hold": "confirmed a restored project", "/api/system-key": "gave a system a new key",
    "/api/policy": "changed what a field is", "/api/policy-approve": "approved what the fields are",
    "/api/release-approve": "approved a model for use"}
BIG = {"/api/setup/files", "/api/add-file", "/api/clear", "/api/clear-file", "/api/catch-up", "/api/stop-list"}  # these may carry a whole file


def policy(page):
    """Only the script that is part of our page may run, so injected text never can."""
    script = re.search(rb"<script>(.*?)</script>", page.replace(b"\r\n", b"\n"), re.DOTALL)[1]
    allowed = base64.b64encode(hashlib.sha256(script).digest()).decode()
    return ("default-src 'none'; style-src 'unsafe-inline'; connect-src 'self'; img-src data:; "
            f"script-src 'sha256-{allowed}'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class NotFound(Exception):
    pass


class Dashboard:
    """Read and change one run. Calls are serialised, since a run has one writer."""

    def __init__(self, runs, setup=None):
        self.runs, self.setup = runs, setup
        self.public = False  # can other computers open this page?
        self.lock = setup.lock if setup else threading.RLock()
        self.wake = threading.Event()  # set when there may be something to tell other systems

    def state(self, name):
        run = self.runs[name]
        co, contract = run.coordinator, run.coordinator.contract
        head, bits = run.manager.latest()
        lineage, served = co.lineage(), co.store.get("served", "models", {})
        keys = [bundle.step_key(e) for done in lineage.values() for e in done.values()]
        parties, sizes = [], {}
        totals = {"admitted": 0, "withdrawn": 0, "inUse": 0, "sealed": 0}
        intake = {"received": 0, "admitted": 0, "refused": {}, "masked": {}}
        worst = 0
        for p in run.providers:
            try:
                summary, counts = p.summary(bits), p.step_sizes(keys)
            except Offline:
                parties.append({"name": p.name, "online": False})
                continue
            parties.append({"name": p.name, "online": True})
            worst = max(worst, summary["participations"])
            for k in totals:
                totals[k] += summary[k]
            for k, n in counts.items():
                sizes[k] = sizes.get(k, 0) + n
            for k in ("received", "admitted"):
                intake[k] += summary["intake"][k]
            for k in ("refused", "masked"):
                for kind, n in summary["intake"][k].items():
                    intake[k][kind] = intake[k].get(kind, 0) + n
        try:
            blockers, known = co.blockers(), True
        except Offline:
            blockers, known = {}, False
        shards = []
        for s in range(contract["training"]["shards"]):
            bad = set(blockers.get(str(s), []))
            shards.append({
                "shard": s, "retired": s not in lineage,
                "inUse": known and str(s) in served and not bad,
                "cells": [{"round": r, "gen": e["gen"], "bad": r in bad,
                           "people": sizes.get(bundle.step_key(e), 0)}
                          for r, e in sorted(lineage.get(s, {}).items())]})
        try:
            checked = run.auditor.done()
            audited = sum(all(checked.get(r["provider"], {}).get(bundle.step_key(e)) == r["update"]
                              for r in e["receipts"]) for done in lineage.values() for e in done.values())
        except Offline:
            audited = None
        breaches = run.desk.breaches()
        release, live = co.last_release(), co.live_synthetic()
        releases = [e for e in co.log if e["type"] == "Release"]
        try:
            plan = co.plan() if blockers or (co.synthetic_runs() and not live) else None
        except Offline:
            plan = None
        return {
            "scenario": name, "scenarios": {n: r.spec["title"] for n, r in self.runs.items()},
            "contract": {k: contract[k] for k in (
                "id", "title", "purpose", "features", "label", "privacy", "training", "consent",
                "model", "retention", "rights", "fairness")},
            "consumer": contract["consumer"]["id"], "parties": parties, "known": known,
            "services": [{"name": "consent-manager", "online": True},
                         {"name": "data-auditor", "online": audited is not None}],
            "audited": audited,
            "separate": bool(run.processes), "languages": self.forms(run), "formWords": WORDS,
            "origin": co.store.get("meta", "origin"), "shards": shards, "intake": intake,
            "consents": totals,
            "release": {k: release[k] for k in ("index", "at", "auc", "epsilon", "groups", "fair")},
            "before": {k: releases[-2][k] for k in ("auc", "fair")} if len(releases) > 1 else None,
            "joined": run.joined(totals["admitted"]) if all(p["online"] for p in parties) else 0, "canSetUp": self.setup is not None,
            "building": self.setup.building() if self.setup else "", "canStartOver": co.can_start_over(), "public": self.public,
            "plan": plan, "useLimits": run.choice("useLimits"), "remindDays": run.choice("remindDays"),
            "exampleNote": run.spec.get("exampleNote", {}).get("known", "").format(1), "endingSoon": len(run.ending()),
            "rebuildBy": run.rebuild_by(),
            "synthetic": bool(live) and "synthetic" not in blockers,
            "approval": {"needed": bool(contract.get("release", {}).get("approval")), "waiting": run.policy.waiting(),
                         "last": run.policy.approval_of(co.last_release()), "rules": bool(run.policy.current()["approval"])},
            "held": run.held, "owed": run.owed(),
            "epsilon": co.epsilon(),
            "auditorEpsilon": auditor_epsilon(contract, worst, co.synthetic_runs()),
            "list": {"seq": head["seq"], "at": head["issuedAt"]},
            "modelsDue": sum(not m["retiredAt"] and not m["current"] for m in run.elsewhere.listing()),
            "openDuties": (sum(not r["answeredAt"] for r in run.desk.requests())
                           + sum(not d["doneAt"] for b in breaches for d in b["duties"].values())),
            "log": [{"index": e["index"], "at": e["at"], "about": about(e)}
                    for e in co.log if e["type"] != "Round"][-12:][::-1],
        }

    @staticmethod
    def forms(run):
        return {k: {"name": TEXT[k]["name"], **TEXT[k]["form"]} for k in run.languages}

    def batch(self, name, shard, round_no):
        run = self.runs[name]
        entry = run.coordinator.lineage().get(shard, {}).get(round_no)
        if entry is None:
            raise NotFound("no such batch in the current model")
        _, bits = run.manager.latest()
        key, parts, done = bundle.step_key(entry), [], run.auditor.done()
        for receipt in entry["receipts"]:
            leaves = run.provider(receipt["provider"]).evidence([key])["leaves"].values()
            consents = run.manager.artefacts([leaf["consentId"] for leaf in leaves])
            parts.append({
                "receipt": receipt,
                "confirmed": done.get(receipt["provider"], {}).get(key) == receipt["update"],
                "people": [self._line(c, bits) for c in consents.values()]})
        return {"shard": shard, "round": round_no, "index": entry["index"], "at": entry["at"],
                "weightsIn": entry["weightsIn"], "weightsOut": entry["weightsOut"], "parts": parts}

    @staticmethod
    def _line(consent, bits):
        return {"consentId": consent["consentId"], "provider": consent["dataProvider"],
                "expiresAt": consent["permission"]["expiresAt"],
                "withdrawn": is_revoked(bits, consent["statusIndex"])}

    def consents(self, name, query, only):
        run = self.runs[name]
        _, bits = run.manager.latest()
        known = [c for p in run.providers for c in p.consent_ids()]
        ids = [c for c in known if c.startswith(query)]
        if query and not ids:  # not a consent ID, so perhaps the organisation's own number
            theirs = run.known_as(query)
            ids = [c for c in known if c in theirs]
        if only == "ending":
            mine = set(ids)
            ids = [c for c in run.ending() if c in mine]  # soonest first
        elif only == "withdrawn":
            gone = set(run.manager.withdrawn_ids())
            ids = [c for c in ids if c in gone]
        found = run.manager.artefacts(ids[:25])
        return {"total": len(ids), "items": [self._line(found[c], bits) for c in ids[:25] if c in found]}

    def receipt(self, name, consent_id):
        found = bundle.personal_receipt(self.runs[name], consent_id)
        if found is None:
            raise NotFound("no such consent")
        return found

    def person(self, name, consent_id):
        run = self.runs[name]
        receipt = self.receipt(name, consent_id)
        report = verify.check(receipt, bundle.trust_file(run))
        live, ends = receipt["revokedAt"] is None, receipt["consent"]["permission"]["expiresAt"]
        gone = receipt["revokedAt"] is not None
        return {"receipt": receipt, "preview": None if gone else run.preview(receipt), "check": report.as_dict(), "access": run.access(consent_id),
                "endsSoon": live and run.clock() < ends < run.clock() + run.choice("remindDays") * DAY}

    def standard(self, name, consent_id):
        run = self.runs[name]
        receipt = self.receipt(name, consent_id)
        return standard.consent_record(receipt, run.clock())

    def withdraw_random(self, name):
        run = self.runs[name]
        if run.coordinator.store.get("meta", "origin", {}).get("own"):
            raise NotPossible("this project holds real consents, so there is no trial withdrawal")
        steps = [bundle.step_key(e) for done in run.coordinator.lineage().values()
                 for e in done.values()]
        provider = secrets.choice(run.providers)
        used = provider.evidence(secrets.SystemRandom().sample(steps, min(5, len(steps))))["leaves"]
        return {"said": run.withdraw_and_say([secrets.choice(list(used.values()))["consentId"]])}

    def check(self, name):
        run = self.runs[name]
        report = verify.check(bundle.audit_bundle(run), bundle.trust_file(run))
        return {**report.as_dict(), "batches": getattr(report, "batches", 0),
                "traced": getattr(report, "traced", 0)}

    def duties(self, name):
        run = self.runs[name]
        return {"requests": run.desk.requests(), "breaches": run.desk.breaches(),
                "openings": run.custodian.openings(), "systems": run.systems.listing(),
                "visits": run.desk.visits()[:50], "staff": run.staff.listing(),
                "roles": {k: r["title"] for k, r in ROLES.items()}}

    # --- One person's own page

    def owner(self, secret):
        """(run, consent ID) that a personal link belongs to, or None."""
        for name, run in self.runs.items():
            consent_id = run.desk.owner_of(secret)
            if consent_id:
                return name, consent_id
        return None

    def me(self, name):
        """The little a personal page needs besides the person's own data."""
        run = self.runs[name]
        contract = run.coordinator.contract
        return {
            "me": True, "scenario": name, "scenarios": {}, "words": WORDS,
            "purpose": run.spec["purposeText"], "useLimits": run.choice("useLimits"),
            "contract": {k: contract[k] for k in ("title", "purpose", "features", "label", "rights")},
            "languages": self.forms(run),
            "release": {"index": run.coordinator.last_release()["index"]}}

    # What a personal link may call. The server fills in whose data it is.
    MINE = {"GET": {"/api/me", "/api/person", "/api/receipt", "/api/notice", "/api/standard"},
            "POST": {"/api/request", "/api/renew", "/api/removal"}}

    # What a connected system's key may call.
    SYSTEM = {"GET": {"/api/status", "/api/events"}, "POST": {"/api/events", "/api/stop-list", "/api/predict"}}
    TRAINS = {"GET": SYSTEM["GET"] | {"/api/models", "/api/clearance", "/api/passport"}, "POST": SYSTEM["POST"] | {"/api/clear", "/api/model"}}

    def system(self, key):
        for name, run in self.runs.items():
            system_id = run.systems.owner(key)
            if system_id:
                return name, system_id
        return None

    def colleague(self, key):
        for name, run in self.runs.items():
            person = run.staff.owner(key)
            if person:
                return name, person
        return None

    def guest(self, key):
        """(run, who for the log, whose data, what they may call) behind a key, or None."""
        kind = key.split("-")[0]
        if kind == "me" and (found := self.owner(key)):
            return found[0], "The person", found[1], self.MINE
        if kind == "sys" and (found := self.system(key)):
            return found[0], "A system", found[1], self.TRAINS if self.runs[found[0]].systems.may(found[1], "trains") else self.SYSTEM
        if kind == "st" and (found := self.colleague(key)):
            return found[0], found[1]["name"], None, ROLES[found[1]["role"]] | {"role": found[1]["role"], "staff": found[1]}
        return None

    def predict(self, name, body, system=None):
        run = self.runs[name]
        if system and not run.systems.may(system, "answers"):
            raise NotPossible("this key may not ask the model")
        return run.coordinator.answer(dict(body["values"]))

    @staticmethod
    def trimmed(path, out, name, role):
        """What a colleague sees of a page that holds more than their job needs."""
        if path == "/api/state":
            return {**out, "role": role, "scenarios": {name: out["scenarios"][name]}}
        if path == "/api/duties":
            return {"requests": out["requests"], "breaches": [], "openings": [], "systems": [], "visits": [], "staff": []}
        return out

    def deliver(self):
        """Tell systems that have an address. What is not taken is sent again next time."""
        for run in list(self.runs.values()):
            with self.lock:
                outbox = run.systems.outbox()
            for system, messages in outbox:  # without the lock: the network can be slow
                took, ids = send(system, messages), [m["id"] for m in messages]
                with self.lock:
                    (run.systems.confirm if took else run.systems.missed)(system["id"], ids)

    def tidy(self):
        """Do the timed duties of every run. A party that is away is tried again next time."""
        for name, run in list(self.runs.items()):
            try:
                with self.lock:
                    done = run.housekeep()
            except Exception as error:  # one failure must not end the timed duties for good
                print(f"[{name}] a timed duty has to wait: {error or type(error).__name__}", flush=True)
            else:
                if done:
                    print(f"[{name}] done on time: {', '.join(done)}", flush=True)

    def export(self, name, what):
        run = self.runs[name]
        if what == "trust.json":
            return json.dumps(bundle.trust_file(run)).encode()
        if what == "compliance.md":
            return compliance.markdown(run).encode()
        if what == "model.json":
            return run.model_file()
        if what == "lineage.ndjson":
            return lineage.encode(run)
        if what != "audit.json.gz":
            raise NotFound("no such file")
        return bundle.encode(bundle.audit_bundle(run), True)

    def restart(self, name):
        """Start every party of ours that has stopped."""
        run = self.runs[name]
        stopped = [party for party, process in run.processes.items() if not process.running]
        for party in stopped:
            run.start_party(party)
        if stopped:
            run.coordinator.react()  # seal what was withdrawn while they were away
        return {"started": stopped}

    def get(self, path, name, q):
        run = self.runs[name]
        return {
            "/api/state": lambda: self.state(name),
            "/api/me": lambda: self.me(name),
            "/api/batch": lambda: self.batch(name, int(q["shard"]), int(q["round"])),
            "/api/consents": lambda: self.consents(name, q.get("q", ""), q.get("only")),
            "/api/person": lambda: self.person(name, q["id"]),
            "/api/receipt": lambda: self.receipt(name, q["id"]),
            "/api/standard": lambda: self.standard(name, q["id"]),
            "/api/notice": lambda: run.notice(run.provider(q["provider"]).name, q["language"]),
            "/api/status": lambda: run.consent_status(q["consent"]),
            "/api/events": lambda: {"events": run.systems.waiting(q["id"])},
            "/api/duties": lambda: self.duties(name),
            "/api/rules": lambda: compliance.rows(run),
            "/api/policy": run.policy.current,
            "/api/privacy": lambda: {**ledger.ledger(run), "across": ledger.across(self.runs)},
            "/api/passport": lambda: run.elsewhere.passport(q["name"]) if "name" in q else run.passport(),
            "/api/models": lambda: run.elsewhere.named(q["name"]) if "name" in q else run.elsewhere.listing(),
            "/api/clearance": lambda: run.elsewhere.evidence(q["clearance"]),
            "/api/example-file": lambda: {"text": run.elsewhere.example()},
            "/api/export": lambda: self.export(name, q["file"]),
        }.get(path)

    def prepare(self, path, body):
        """Setting up a project. This needs no project to be open yet."""
        work = self.setup
        if work is None:
            raise NotPossible("projects cannot be set up in this mode")
        return {
            "/api/setup": work.status, "/api/setup/files": lambda: work.choose(list(body["files"])),
            "/api/setup/example": lambda: work.choose([{"name": f.name, "text": f.text} for f in example()]),
            "/api/setup/look": lambda: work.look(body), "/api/setup/forget": work.forget,
            "/api/setup/create": lambda: work.create(body)}.get(path)

    @staticmethod
    def clear(run, body, file=None):
        if body.get("sameTerms") is not True:
            raise NotPossible("please confirm that the model has the same purpose and keeps what the notice promised (sameTerms)")
        if file:
            return run.elsewhere.clear_file(file, body.get("provider"))
        return run.elsewhere.clear(list(body["people"]), body.get("provider"), list(body.get("fields", [])))

    def add_file(self, run, body):
        taken, refused = run.add_people(body["provider"], Upload(str(body["name"])[:100], str(body["text"]).removeprefix("\ufeff")))
        return {"taken": taken, "refused": refused}

    def post(self, path, name, body):
        run = self.runs[name]
        return {
            "/api/try": lambda: self.withdraw_random(name),
            "/api/rebuild": lambda: run.rebuild(body.get("everyone") is True),
            "/api/link": lambda: {"token": run.personal_link(body["id"])},
            "/api/events": lambda: {"confirmed": run.systems.confirm(body["id"], list(body["events"]), body.get("stopped") is True)},
            "/api/system": lambda: run.connect_system(str(body["name"]), str(body.get("url", "")), body.get("answers") is True, body.get("trains") is True),
            "/api/stop-list": lambda: {"stop": run.stop_list([str(c) for c in list(body["consents"])])},
            "/api/catch-up": lambda: dict(zip(("new", "at"), run.catch_up(str(body["text"])))),
            "/api/release-hold": lambda: run.release_hold(str(body["reason"])) or {},
            "/api/staff": lambda: run.staff.add(str(body["name"]), body["role"], body.get("days", 90), body.get("second") is True),
            "/api/system-key": lambda: run.systems.new_key(body["id"]),
            "/api/policy": lambda: run.policy.change(body["field"], body.get("class"), str(body.get("question", "")), "The operator"),
            "/api/policy-approve": lambda: run.policy.approve(body["version"], str(body["reason"]), body["who"]),
            "/api/release-approve": lambda: run.policy.approve_release(body["release"], str(body["reason"]), body["who"]),
            "/api/staff-remove": lambda: run.staff.remove(body["id"]) or {},
            "/api/predict": lambda: self.predict(name, body, body.get("id")),
            "/api/system-remove": lambda: run.systems.remove(body["id"]) or {},
            "/api/lawful": lambda: run.lawful_open(
                body["id"], str(body["authority"]), str(body["reason"])),
            "/api/check": lambda: self.check(name),
            "/api/drill": lambda: drills.run(bundle.audit_bundle(run), bundle.trust_file(run)),
            "/api/enrol": lambda: {"consentId": run.enrol(
                body["provider"], body["language"], body["agree"] is True, dict(body["values"]),
                str(body["name"])[:200], str(body["note"])[:5000], body["adult"] is True,
                body.get("maxUses"), body.get("synthetic", True) is True)},
            "/api/renew": lambda: {"consentId": run.renew(
                body["id"], body["language"], body.get("maxUses"), body["synthetic"] is True)},
            "/api/removal": lambda: run.prove_removal(body["id"]),
            "/api/request": lambda: run.request(
                body["kind"], body["id"], str(body.get("text", "")), body.get("changes")),
            "/api/answer": lambda: run.answer_request(body["id"], str(body["text"])),
            "/api/breach": lambda: {"id": run.breach(body["provider"], dict(body["facts"]))["id"]},
            "/api/breach-facts": lambda: run.desk.complete(body["id"], dict(body["facts"])) or {},
            "/api/duty": lambda: run.duty_done(body["id"], body["duty"]) or {},
            "/api/restart": lambda: self.restart(name), "/api/add-file": lambda: self.add_file(run, body),
            "/api/attack": run.attack,
            "/api/links": lambda: {"links": run.everyones_links(body["provider"], body.get("again") is True)},
            "/api/clear": lambda: self.clear(run, body),
            "/api/clear-file": lambda: self.clear(run, body, Upload(str(body["name"])[:100], str(body["text"]).removeprefix("\ufeff"))),
            "/api/model": lambda: run.elsewhere.register(
                body["name"], body["clearance"], body.get("whole") is True, body.get("file") or "", body.get("by", "The operator")),
            "/api/model-retire": lambda: run.elsewhere.retire(body["model"]),
        }.get(path)


def about(entry):
    kind = entry["type"]
    if kind == "Release":
        return "model released after inspection"
    if kind == "Pause":
        return f"part {', '.join(str(s + 1) for s in entry['shards'])} taken out of use{' for a rebuild, because a consent ran out' if entry.get('reason') else ' after a withdrawal'}"
    if kind == "Approval":
        return "model approved for use by a reviewer"
    if kind == "Rollback":
        return f"part {entry['shard'] + 1} rolled back to step {entry['toRound']}"
    if kind == "Retire":
        return f"part {entry['shard'] + 1} dropped, {entry['reason']}"
    return {"Start": "contract accepted", "Synthetic": "synthetic data published",
            "SyntheticWithdrawn": "synthetic data withdrawn",
            "SyntheticDiscard": "synthetic data discarded: " + entry.get("reason", ""),
            "Discard": "step discarded: " + entry.get("reason", "")}.get(kind, kind)


def make_handler(dash, token, port, public=None):
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
    if public:
        hosts |= {public, public.removesuffix(":443")}

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "consenttrace", ""
        timeout = 60  # a visitor that stalls does not hold a thread for ever

        def log_message(self, *args):
            pass

        def reply(self, status, body, kind="application/json", csp="default-src 'none'"):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode("utf-8", "replace")  # a lone surrogate must not end the call
            self.send_response(status)
            for key, value in {
                    "Content-Type": kind, "Content-Length": str(len(body)),
                    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                    "Referrer-Policy": "no-referrer", "Content-Security-Policy": csp,
                    **({"Strict-Transport-Security": "max-age=31536000"} if public else {})}.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def handle_call(self, post):
            # The Host check stops other sites from reaching us by DNS rebinding.
            if self.headers.get("Host") not in hosts:
                return self.reply(403, {"error": "wrong host"})
            url = urlsplit(self.path)
            if url.path == "/" and not post:
                page = PAGE.read_bytes()
                return self.reply(200, page, "text/html; charset=utf-8", policy(page))
            given, mine = self.headers.get("X-Token", ""), None
            if not secrets.compare_digest(given.encode(), token.encode()):
                with dash.lock:
                    mine = dash.guest(given)
                if mine is None:
                    return self.reply(401, {"error": "this link is not valid. Open the newest one"})
                person = mine[3].get("staff")
                if person and url.path != "/api/code" and dash.runs[mine[0]].staff.needs_code(person, self.headers.get("X-Sitting", "")):
                    return self.reply(401, {"error": "enter the code from your authenticator app", "code": True})
                if url.path not in mine[3]["POST" if post else "GET"] and not (person and post and url.path == "/api/code"):
                    return self.reply(403, {"error": "a personal link opens only your own page"
                                            if mine[3] is dash.MINE else "this key cannot do that"})
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            starting = url.path.startswith("/api/setup")
            with dash.lock:
                name = mine[0] if mine else q.get("run") or next(iter(dash.runs), None)
            if name is None and url.path == "/api/state":
                return self.reply(200, {"empty": True})
            if name not in dash.runs and not starting:
                return self.reply(404, {"error": "no such run"})
            try:
                if post:
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 <= size <= (MOST_FILE_BYTES if url.path in BIG else MOST_BYTES):
                        self.close_connection = True
                        return self.reply(413, {"error": "the files are too large. Up to 80 MB fit" if starting else "too large"})
                    q = json.loads(self.rfile.read(size) or b"{}")
                if starting:
                    if post == (url.path == "/api/setup"):
                        return self.reply(404, {"error": "no such page"})
                    action = dash.prepare(url.path, q)
                    return self.reply(200, action()) if action else self.reply(404, {"error": "no such page"})
                whose = mine and mine[2]
                if whose:
                    q["id"] = whose
                if mine and post:
                    q["by"] = mine[1]
                if post:  # who approves comes from the link, never from the request
                    q["who"] = mine[3].get("staff") if mine else None
                if url.path == "/api/code":
                    with dash.lock:
                        return self.reply(200, dash.runs[name].staff.enter(mine[3]["staff"], str(q["code"])) if mine and post and mine[3].get("staff") else {})
                action = (dash.post if post else dash.get)(url.path, name, q)
                if action is None:
                    return self.reply(404, {"error": "no such page"})
                if post and url.path == "/api/request" and q["kind"] == "erasure":
                    dash.runs[name].note_withdrawal([q["id"]])  # counts from now, even while a rebuild runs
                with dash.lock:
                    out = action()
                    if url.path in LOGGED:
                        dash.runs[name].desk.note_visit(mine[1] if mine else "The operator", LOGGED[url.path], self.about_whom(name, url.path, q))
                if mine and "role" in mine[3]:
                    out = dash.trimmed(url.path, out, name, mine[3]["role"])
                if post:
                    dash.wake.set()
                self.reply(200, out, "application/octet-stream" if isinstance(out, bytes)
                           else "application/json")
            except NotFound as error:
                self.reply(404, {"error": str(error)})
            except (TrainingError, NotPossible, RightsError, ConsentError, ProviderError,
                    SystemsError, StaffError, ProjectError, PolicyError) as error:
                self.reply(409, {"error": str(error)})
            except Offline as error:
                self.reply(503, {"error": str(error)})
            except (KeyError, ValueError, TypeError, AttributeError, StopIteration):
                self.reply(400, {"error": "that request does not make sense"})

        @staticmethod
        def about_whom(name, path, q):
            """The consent a call was about, if it was about one."""
            if path == "/api/answer":
                return next((r["consentId"] for r in dash.runs[name].desk.requests() if r["id"] == q["id"]), None)
            return q["id"] if path in ("/api/person", "/api/receipt", "/api/standard", "/api/link", "/api/lawful", "/api/renew",
                                       "/api/removal", "/api/request") else None

        def do_GET(self):
            self.handle_call(False)

        def do_POST(self):
            self.handle_call(True)

    return Handler


class QuietServer(ThreadingHTTPServer):
    # On Windows, reusing an address would let two programs share one port.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def handle_error(self, request, client_address):
        """A browser that closes a page early is normal. Anything else is still shown."""
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError, ssl.SSLError)):
            super().handle_error(request, client_address)


def make_server(runs, port, token=None, host="127.0.0.1", public=None, cert=None, key=None, setup=None):
    """`public` is the https address people use. TLS is done here, or by a proxy in front."""
    if public:
        parts = urlsplit(public if "://" in public else "https://" + public)
        if parts.scheme != "https" or not parts.hostname or parts.path not in ("", "/"):
            raise NotPossible("the public address must look like https://consent.example.org")
        public = parts.netloc.lower()
    if host not in LOOPBACK and not (public and cert and key):
        raise NotPossible("to let other computers connect, give --public, --cert and --key")
    token = token or secrets.token_urlsafe(24)
    try:
        server = QuietServer((host, port), BaseHTTPRequestHandler)
    except OSError:
        if public:
            raise NotPossible(f"port {port} is not free") from None
        server = QuietServer((host, 0), BaseHTTPRequestHandler)  # any free one: the link says which
    if cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        # The handshake runs in the visitor's own thread, so a slow one keeps nobody else waiting.
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    server.dash = Dashboard(runs, setup)
    server.dash.public = bool(public)
    port = server.server_address[1]
    server.RequestHandlerClass = make_handler(server.dash, token, port, public)
    where = f"https://{public}" if public else f"http{'s' if cert else ''}://127.0.0.1:{port}"
    return server, f"{where}/#{token}"


def serve(runs, port, show=False, **where):
    server, url = make_server(runs, port, **where)
    if show:
        webbrowser.open(url)
    dash = server.dash

    def on_time():
        due = 0
        while True:
            if time.monotonic() >= due:
                dash.tidy()
                due = time.monotonic() + TIDY_SECONDS
            dash.deliver()
            dash.wake.wait(max(0, due - time.monotonic()))
            dash.wake.clear()

    threading.Thread(target=on_time, daemon=True).start()
    print(f"\nDashboard: {url}\nPress Ctrl+C to stop.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
    return 0
