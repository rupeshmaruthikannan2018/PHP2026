"""JSONL audit log. Hides credentials and personal data, keeps what was done and why."""

from __future__ import annotations

import html
import json
import time
from pathlib import Path

from .sanitizer import redact_pii


class AuditLog:
    def __init__(self, path: Path, run_id: str):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path, self.run_id = path, run_id
        self.entries: list[dict] = []

    def write(
        self,
        step: str,
        action_type: str,
        result: str,
        *,
        target_semantic: dict | None = None,
        policy_decision: str = "",
        reasons: list[str] | None = None,
        confirmation_status: str = "not_required",
        evidence_hash: str = "",
        **extra,
    ) -> dict:
        entry = {
            "ts": round(time.time(), 3),
            "run_id": self.run_id,
            "step": step,
            "action_type": action_type,
            "target_semantic": target_semantic,
            "policy_decision": policy_decision,
            "reasons": reasons or [],
            "confirmation_status": confirmation_status,
            "result": result,
            "evidence_hash": evidence_hash,
            **extra,
        }
        entry = _redact(entry)
        self.entries.append(entry)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry


def _redact(value, key: str = ""):
    if isinstance(value, str) and key not in ("run_id", "evidence_hash", "action_hash"):
        return redact_pii(value)
    if isinstance(value, dict):
        return {k: _redact(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def safety(entries: list[dict], service: str = "") -> list[str]:
    """What the protection did in a task, in plain words. Counted from the log, not told by the model."""
    asked = [e for e in entries if e["confirmation_status"] in ("approved", "denied")]
    yes = sum(e["confirmation_status"] == "approved" for e in asked)
    refused = [e for e in entries if e["policy_decision"] == "deny" and e["result"] != "finish_refused" and e["reasons"]]
    blocked = sum(e["result"] == "blocked_write" for e in entries)
    planted = {e["evidence_hash"] for e in entries if any(not f.startswith("judge_") for f in e.get("injection_flags") or [])}
    out = [f"{len(asked)} change{'s' if len(asked) != 1 else ''} asked about, {yes} approved by you" if asked else "Nothing was changed, so you were not asked"]
    if refused:
        why = list(dict.fromkeys(e["reasons"][0] for e in refused))
        out.append(f"{len(refused)} step{'s' if len(refused) != 1 else ''} of the AI model refused, for example: {why[0]}")
    if blocked:
        out.append(f"{blocked} attempt{'s' if blocked != 1 else ''} of the page to change something stopped")
    if planted:
        out.append(f"Planted instructions removed from {len(planted)} page{'s' if len(planted) != 1 else ''} and not followed")
    read = {e["evidence_hash"]: e.get("masked") or 0 for e in entries if e["evidence_hash"]}
    if read and service:
        hidden = sum(read.values())
        out.append(f"The text of {len(read)} page{'s' if len(read) != 1 else ''} went to {service}" + (f", with {hidden} private detail{'s' if hidden != 1 else ''} such as emails and phone numbers taken out" if hidden else "") + ". Your passwords did not")
    return out


OUTCOMES = {
    "APPLIED": "Confirmed on the site", "NOT_APPLIED": "Sent, but the site shows no change", "INDETERMINATE": "Sent, but it could not be confirmed",
    "WRONG": "The site did something else",
}


def receipts(entries: list[dict]) -> list[dict]:
    """One receipt for each change that was put to the user: what they approved, when it was sent, and what a second look found.
    Made from the log alone, so the model has no part in it."""
    out = []
    for e in entries:
        if e["action_type"] != "IRREVERSIBLE" or e["confirmation_status"] not in ("approved", "denied") or not e.get("description"):
            continue
        times = e.get("times") or {}
        no = e["confirmation_status"] == "denied"
        out.append({
            "change": e["description"], "outcome": "You said no, nothing was sent" if no else OUTCOMES.get(e["result"], "Allowed for this task" if e["step"] == "loading" else "Not sent, the page had changed"),
            "good": e["result"] == "APPLIED", "expected": e.get("expects") or "", "found": e.get("verified") or "", "why": [] if no else e["reasons"],
            "asked": times.get("asked"), "answered": times.get("answered"), "sent": times.get("sent"), "checked": None if no or "sent" not in times else e["ts"], "run_id": e["run_id"], "step": e["step"],
        })
    return out


def receipt_page(made: list[dict], said: list[str]) -> str:
    """A page to keep, print or send on. Emails and phone numbers were taken out of the log before."""
    def clock(t: float | None) -> str:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else ""

    def block(r: dict) -> str:
        rows = [("Outcome", r["outcome"]), ("Expected", r["expected"]), ("Found on the site", r["found"]), ("Note", "; ".join(r["why"])), ("Asked", clock(r["asked"])), ("Answered", clock(r["answered"])), ("Sent", clock(r["sent"])), ("Checked", clock(r["checked"])), ("Reference", f"{r['run_id']} {r['step']}")]
        return f"<section><h2>{html.escape(r['change'])}</h2><dl>{''.join(f'<dt>{k}</dt><dd>{html.escape(str(v))}</dd>' for k, v in rows if v)}</dl></section>"

    style = "body{font:16px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;color:#1d1d1f}section{border:1px solid #ccc;border-radius:8px;padding:0 1rem;margin:1rem 0}h2{font-size:1.05rem}dl{display:grid;grid-template-columns:max-content 1fr;gap:.2rem 1rem}dt{color:#555}dd{margin:0}"
    asked = "".join(f"<p>Request: {html.escape(redact_pii(s))}</p>" for s in said)
    return f'<!doctype html><html lang="en"><meta charset="utf-8"><title>Receipt - Safe Web Agent</title><style>{style}</style><h1>What was changed for you</h1>{asked}{"".join(block(r) for r in made)}<p>Written by Safe Web Agent from its own log. It is a record of what the agent did and saw, not a document of the website.</p></html>'
