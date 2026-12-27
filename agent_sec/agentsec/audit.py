"""JSONL audit log. Hides credentials and personal data, keeps what was done and why."""

from __future__ import annotations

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


def safety(entries: list[dict]) -> list[str]:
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
    return out
