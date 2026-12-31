"""The report: one JSON file, and one HTML page that needs nothing from the network."""
from __future__ import annotations

import difflib
import re
from collections import Counter
from pathlib import Path

from . import kin, support, waits
from .iam import rank

PAGE = Path(__file__).with_name("report.html")


def _rel(f, base) -> str:
    return Path(f).relative_to(base).as_posix() if f and Path(f).is_relative_to(base) else str(f)


def data(result, base: Path, patch: str, plan=None) -> dict:
    still = {(p["start"], p["goal"]) for p in result.paths_after}
    changes = []
    for number, c in enumerate(result.changes, 1):
        diff = "" if c.blocked else _own_diff(result, c)
        order = {"used": 0, "blind": 1, "keep": 2, "assumed": 3, "unused": 4, "restored": 5}
        rows = {}
        for d in sorted(c.decisions, key=lambda d: (order[d.verdict], *rank(d.action))):
            rows.setdefault((d.action, d.verdict), {"action": d.action, "verdict": d.verdict, "why": d.reason,
                                                    "count": d.count, "last": d.last[:10]})
        changes.append({
            "owners": _owners(c), "principals": c.principals,
            "cloud": c.cloud, "originals": [] if c.kind in ("rbac", "harden", "quarantine", "lift") else [
                [s.to_json() for s in old] for old, _ in c.pairs],
            **({"rules": c.before} if c.kind == "rbac" else {}),
            "number": number, "chosen": c.chosen, "title": c.title, "tier": c.tier, "kind": c.kind, "ask": c.ask,
            "file": _rel(c.file, base), "line": c.line,
            "who": [p.split(":", 5)[-1] if p.startswith("arn:") else p for p in c.principals],
            "review": c.review, "wait": waits.answer(c.review), "unread": c.unread,
            "scope": c.scope, "ruling": c.ruling, "notes": c.notes, "blocked": c.blocked,
            "proof": c.proof, "replayed": c.replayed,
            "broken": len(c.broken), "backtest": c.backtest, "verdicts": Counter(r["verdict"] for r in rows.values()),
            "decisions": list(rows.values())[:400], "decision_count": len(rows),
            "kin": kin.kin(*kin.split(c.decisions)), "near": kin.near(*kin.split(c.decisions)), "diff": diff})
    return {
        "kind": result.kind, "until": result.until,
        "stats": result.stats, "coverage": _rel(result.coverage, base), "changes": changes,
        "skipped": [{"title": s.title, "reason": s.reason, "kind": s.kind, "cloud": s.cloud, "text": s.text} for s in result.skipped],
        "findings": [{**f, "file": _rel(f["file"], base)} for f in result.findings],
        "idle": [{"name": d["name"], "kind": d["kind"], "cloud": d["cloud"], "address": d["address"], "file": _rel(d["file"], base),
                  "line": d["line"], "size": d["size"], "days": d["days"], "off": d["off"], "hold": d["hold"]} for d in result.dormant],
        "support": {n: support.rows(n) for n in sorted({c.cloud for c in result.changes})},
        "warnings": result.warnings, "notes": result.notes, "terraform_plan": plan,
        "paths": [{**p, "closed": (p["start"], p["goal"]) not in still} for p in result.paths_before]}


def _owners(c) -> list:
    """Terraform addresses that hold the policy once the change is in."""
    if c.lives_in:
        return [c.lives_in]
    if c.kind == "role":
        return [c.source.row["address"]]
    if c.kind == "rbac":  # cluster-admin is replaced by a role of its own
        return [c.title if c.source.kind in ("Role", "ClusterRole") else f"ClusterRole/{c.source.name}-least-privilege"]
    if c.kind == "replace-managed":
        return [c.source.address.replace("_policy_attachment.", "_policy.")]
    return sorted(a for a in getattr(c.source, "owners", None) or [] if not a.startswith("("))


def sarif(report: dict, version: str) -> dict:
    """The findings and changes for GitHub code scanning and other tools that read SARIF 2.1.0."""
    levels = {"critical": "error", "high": "error", "medium": "warning", "low": "note"}
    score = {"critical": "9.5", "high": "8.0", "medium": "5.5", "low": "3.0"}
    rules, results = {}, []

    def add(rule, name, severity, text, file, line, what):
        rules.setdefault(rule, {"id": rule, "shortDescription": {"text": name}, "defaultConfiguration": {
            "level": levels[severity]}, "properties": {"security-severity": score[severity], "tags": ["security"]}})
        results.append({"ruleId": rule, "level": levels[severity], "message": {"text": text},
                        "partialFingerprints": {"trimguard/v1": f"{rule}:{what}"},
                        "locations": [{"physicalLocation": {"artifactLocation": {"uri": file},
                                                            "region": {"startLine": max(1, line or 1)}}}]})
    for f in report["findings"]:
        if f["file"]:
            add(f["id"], f["title"], f["severity"], f"{f['title']}: {f['target']}. {f['fix']}.", f["file"], f["line"],
                f["target"])
    for c in report["changes"]:
        gone = c["verdicts"].get("unused", 0) + c["verdicts"].get("assumed", 0)
        if not c["blocked"] and gone:
            add("UNUSED_PERMISSIONS", "Policy grants permissions nobody uses", "high",
                f"{c['title']} grants {gone} permissions that the logs do not show anyone using.", c["file"], c["line"],
                c["title"])
    return {"$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0", "runs": [{
        "tool": {"driver": {"name": "TrimGuard", "version": version, "rules": list(rules.values())}},
        "results": results}]}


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


def html(report: dict, advice: dict | None = None) -> str:
    import json
    # "<" is escaped so that no name taken from the user's files can end the script element.
    def blob(x):
        return json.dumps(x).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    before, middle, after = re.split(r"/\*DATA\*/null|/\*ADVICE\*/null", PAGE.read_text(encoding="utf-8"))
    return before + blob(report) + middle + blob(advice) + after
