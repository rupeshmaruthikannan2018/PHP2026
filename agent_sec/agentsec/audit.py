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
