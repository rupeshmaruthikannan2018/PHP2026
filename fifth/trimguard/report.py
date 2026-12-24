"""The report: one JSON file, and one HTML page that needs nothing from the network."""
from __future__ import annotations

import difflib
from collections import Counter
from pathlib import Path

PAGE = Path(__file__).with_name("report.html")


def _rel(f, base) -> str:
    return Path(f).relative_to(base).as_posix() if f and Path(f).is_relative_to(base) else str(f)


def data(result, base: Path, patch: str, plan=None) -> dict:
    still = {(p["start"], p["goal"]) for p in result.paths_after}
    changes = []
    for c in result.changes:
        diff = "" if c.blocked else _own_diff(result, c)
        order = {"used": 0, "blind": 1, "keep": 2, "assumed": 3, "unused": 4}
        rows = {}
        for d in sorted(c.decisions, key=lambda d: (order[d.verdict], d.action)):
            rows.setdefault((d.action, d.verdict), {"action": d.action, "verdict": d.verdict, "why": d.reason,
                                                    "count": d.count, "last": d.last[:10]})
        changes.append({
            "title": c.title, "tier": c.tier, "kind": c.kind, "file": _rel(c.file, base), "line": c.line,
            "who": [p.split(":", 5)[-1] if p.startswith("arn:") else p for p in c.principals],
            "review": c.review, "notes": c.notes, "blocked": c.blocked, "proof": c.proof, "replayed": c.replayed,
            "broken": len(c.broken), "backtest": c.backtest, "verdicts": Counter(r["verdict"] for r in rows.values()),
            "decisions": list(rows.values())[:400], "decision_count": len(rows), "diff": diff})
    return {
        "stats": result.stats, "coverage": _rel(result.coverage, base), "changes": changes,
        "skipped": [{"title": s.title, "reason": s.reason, "kind": s.kind} for s in result.skipped],
        "findings": [{**f, "file": _rel(f["file"], base)} for f in result.findings],
        "warnings": result.warnings, "notes": result.notes, "terraform_plan": plan,
        "paths": [{**p, "closed": (p["start"], p["goal"]) not in still} for p in result.paths_before]}


def _own_diff(result, c) -> str:
    """The part of the patch that belongs to one change."""
    from .refine import apply_edits
    out = []
    files = {e.file for e in c.edits}
    new = apply_edits({f: result.originals[f] for f in files}, c.edits)
    for f in sorted(files):
        lines = difflib.unified_diff(result.originals[f].splitlines(), new[f].splitlines(), lineterm="", n=2)
        out += list(lines)[2:]
    return "\n".join(out)


def html(report: dict) -> str:
    import json
    # "<" is escaped so that no name taken from the user's files can end the script element.
    blob = json.dumps(report).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return PAGE.read_text(encoding="utf-8").replace("/*DATA*/null", blob)
