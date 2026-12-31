"""What people decided about a change, kept with the code. A rejected change stays away until there is newer evidence.

What was given back after a refusal is protected by a mark in the code itself, see marks.py.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import date, timedelta
from pathlib import Path

import yaml

from . import marks, textfile

FILE = "trimguard-decisions.yaml"
HEAD = "# Written by trimguard --reject and --approve. Commit it with the code. The last entry for a policy counts.\n"
FIELDS = {"policy", "cloud", "decision", "why", "by", "on", "until", "evidence_until", "policy_digest", "change_digest"}
REJECTED, APPROVED = "rejected", "approved"
_BACK = re.compile(re.escape(marks.KEEP) + r": given back on (\d{4}-\d\d-\d\d)")


def read(root: Path) -> list[dict]:
    path = Path(root) / FILE
    if not path.exists():
        return []
    try:
        rows = yaml.safe_load(textfile.read(path)) or []
        for r in rows:
            if set(r) - FIELDS or r["decision"] not in (REJECTED, APPROVED) or not isinstance(r["policy"], str):
                raise ValueError(f"an entry it does not know: {r}")
            r["until"], r["evidence_until"] = marks.day(r.get("until")), marks.day(r["evidence_until"])
        return rows
    except (yaml.YAMLError, ValueError, KeyError, TypeError) as err:
        raise ValueError(f"{path}: {err!r}" if isinstance(err, KeyError) else f"{path}: {err}") from None


def record(root: Path, chosen, decision: str, why: str, by: str, until: str) -> None:
    """Add one entry for each of these changes."""
    path = Path(root) / FILE
    old = textfile.read(path) if path.exists() else HEAD
    rows = []
    for c in chosen:
        row = {"policy": c.title, "cloud": c.cloud, "decision": decision, "why": why, "by": by or _me(root),
               "on": date.today(), "until": marks.day(until), "evidence_until": marks.day(c.scope.get("to")),
               "policy_digest": digest(c, False), "change_digest": digest(c, True)}
        rows.append({k: v for k, v in row.items() if v})
    fresh = old.rstrip("\n") + "\n" + yaml.safe_dump(rows, sort_keys=False, allow_unicode=True, width=1000)
    path.write_text(fresh, encoding="utf-8")


def _me(root: Path) -> str:
    run = subprocess.run(["git", "-C", str(root), "config", "user.name"], capture_output=True, text=True)
    return run.stdout.strip()


def digest(c, result: bool) -> str:
    """Of the policy as it was, or of the exact change to it."""
    plain = lambda side: sorted(json.dumps(s if isinstance(s, dict) else s.to_json(), sort_keys=True) for s in c.everywhere(side))
    return hashlib.sha256(json.dumps([plain(0), plain(1) if result else None]).encode()).hexdigest()[:16]


def recall(rows: list[dict], changes, min_days: float):
    """Apply what was decided before. Only newer logs, a changed policy or a new decision bring a rejected change back."""
    last = {(r.get("cloud", "aws"), r["policy"]): r for r in rows}
    for c in changes:
        r = last.get((c.cloud, c.title))
        if r is None or c.blocked:
            continue
        said = f"{r['decision']}{' by ' + r['by'] if r.get('by') else ''} on {r.get('on', 'an unknown day')}" \
               f"{': ' + r['why'] if r.get('why') else ''}"
        c.ruling = {k: str(r[k]) for k in ("decision", "by", "on", "why") if r.get(k)}
        if r["decision"] == APPROVED:
            if r.get("change_digest") == digest(c, True):
                c.notes.append(f"This exact change was {said}")
            else:
                c.ruling = {}
                c.review.append(f"another form of this change was {said}. Look at it again")
            continue
        due = r["until"] or r["evidence_until"] and r["evidence_until"] + timedelta(days=min_days)
        if r.get("policy_digest") != digest(c, False):
            c.review.append(f"the policy has changed since this was {said}")
        elif due and c.scope.get("to", "") >= due.isoformat():
            c.review.append(f"it was {said}. The logs are newer now, so decide again")
        else:
            c.blocked, c.chosen = f"it was {said}. " + (
                f"It is offered again when the logs reach {due}" if due else "Take the entry away to have it offered again"), False


def given_back(texts: dict[str, str], ends: str, min_days: float) -> list[str]:
    """Permissions that came back long ago are still protected. Say so once there is enough new evidence to judge them."""
    out = []
    for f, text in sorted(texts.items()):
        for m in _BACK.finditer(text):
            if ends and (date.fromisoformat(ends[:10]) - date.fromisoformat(m[1])).days >= min_days:
                out.append(f"{Path(f).name}:{text.count(chr(10), 0, m.start()) + 1}: a permission was given back on {m[1]} and is "
                           "protected since then. If the owner agrees, take the comment away and it is judged again")
    return out
