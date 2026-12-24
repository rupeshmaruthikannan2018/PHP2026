"""After a merge: find work that is now refused, and give back exactly that permission.

Refused calls can also come from an intruder trying a stolen key, so nothing here is ever
marked as verified. A person has to recognise the job first.
"""
from __future__ import annotations

import json
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import catalog, opa
from .engine import Inputs, Result, read_usage, reread
from .iam import Statement, allows, parse_policy, parse_statement
from .prove import never_wider
from .refine import Change, Decision, Refiner, Skipped, add_statements, apply_edits
from .tfmodel import Project

RESTORED = "restored"


@dataclass
class Removed:
    """What an earlier run took away, as its report.json tells it."""
    title: str
    owners: list
    principals: list
    originals: list = field(default_factory=list)  # list[list[Statement]], one per distinct instance
    until: str = ""  # end of the log that run had


def read_reports(path: Path) -> list[Removed]:
    """One report.json, or a folder that keeps the report of every run."""
    path = Path(path)
    files = sorted(path.rglob("*.json")) if path.is_dir() else [path]
    if not files:
        raise ValueError(f"{path} holds no report.json")
    return [r for f in files for r in _read_report(f)]


def _read_report(path: Path) -> list[Removed]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        gone = [Removed(c["title"], c["owners"], c["principals"],
                        [[parse_statement(s) for s in o] for o in c["originals"]], data["until"])
                for c in data["changes"] if not c["blocked"] and c["kind"] in ("edit", "delete", "replace-managed")]
        return gone
    except (KeyError, TypeError, AttributeError, ValueError) as err:
        raise ValueError(f"{path} is not a report.json this version can read ({err!r})") from None


def _held(project: Project, arn: str) -> list[Statement]:
    p = project.principals[arn]
    out = []
    for h in [p, *(project.principals[g] for g in p.groups)]:
        out += [v for d in h.policies for st in d.statements for v in st.values]
        out += [s for m in project.managed if m.principal == h.arn
                for s in parse_policy(catalog.managed_policies()[m.policy_arn])]
    return out


def run(inputs: Inputs, report: Path, log=lambda msg: None) -> Result:
    started = time.perf_counter()
    removed = read_reports(report)
    usage = read_usage(inputs)
    state = json.loads(inputs.state.read_text()) if inputs.state else None
    project = Project(inputs.terraform, state, inputs.account, inputs.region)
    usage.adopt(project.principals)
    refiner = Refiner(project, usage, None, inputs.settings)
    docs = {addr: d for d in project.documents.values() for addr in d.owners}
    since = min((r.until for r in removed), default="")
    late = {k: when for k, when in usage.refused.items() if when > since}
    log(f"{len(late)} different calls were refused after {since[:10] or 'the log began'}")
    policies = defaultdict(list)  # the same policy can have been trimmed more than once
    for r in removed:
        policies[tuple(r.owners)].append(r)

    changes, skipped, matched = [], [], set()
    for owners, runs in policies.items():
        wanted = defaultdict(list)  # (resources, not resources, condition, which run) -> [(action, when)]
        doc = next((docs[o] for o in owners if o in docs), None)
        known = project.symbols(doc.module) if doc else {}
        for (who, action, resource), when in sorted(late.items(), key=lambda x: (x[0][0], x[0][1], str(x[0][2]))):
            if (who, action, resource) in matched:
                continue  # another policy gives it back already
            item, old = next(((r, s) for r in reversed(runs) if who in r.principals and when > r.until
                              for o in r.originals if allows(o, action, resource)
                              for s in o if s.effect == "Allow" and s.matches(action, resource)), (None, None))
            if old is None:
                continue  # it was refused before the change too
            if who in project.principals and allows(_held(project, who), action, resource):
                continue  # already given back, or refused for another reason
            matched.add((who, action, resource))
            reach = refiner.narrowed(action, old, {resource}, known)
            key = (tuple(reach), old.not_resources, old.condition, runs.index(item))
            wanted[key].append((action, when))
        if not wanted:
            continue
        new = [Statement("Allow", tuple(sorted({a for a, _ in v})), (), r, nr, c)
               for (r, nr, c, _), v in wanted.items()]
        within = [runs[key[3]].originals for key in wanted]
        decisions = [Decision(a, RESTORED, "refused after the change", 1, when)
                     for v in wanted.values() for a, when in v]
        if doc is None or doc.hold:
            why = "the policy it was in is gone from the code" if doc is None else doc.hold
            names = ", ".join(sorted({d.action for d in decisions}))
            text = json.dumps([s.to_json() for s in new])
            skipped.append(Skipped(runs[-1].title, f"{names} is refused now, but {why}. Add this by hand: {text}"))
            continue
        changes.append(_change(project, doc, runs, new, within, decisions, known))
    reread(inputs, project, None, changes, dict(project.texts))
    for c in changes:
        if not c.blocked:
            _verify(c, late)
    files = apply_edits(project.texts, [e for c in changes if not c.blocked for e in c.edits])
    log(f"{sum(not c.blocked for c in changes)} policies need something back, "
        f"{len(late) - len(matched)} refused calls have nothing to do with the earlier change")
    stats = {"events": usage.events, "days": round(usage.days, 1), "refused": len(late), "matched": len(matched),
             "seconds": {"all": round(time.perf_counter() - started, 2)}}
    result = Result(Path(inputs.terraform).resolve(), changes, skipped, [], [], [], files,
                    {f: project.texts[f] for f in files}, [], [], stats, kind="restore")
    return result


def _change(project, doc, runs, new, within, decisions, known) -> Change:
    text = project.texts[doc.file]
    count = max(len(st.values) for st in doc.statements)
    pairs = []
    for i in range(count):
        now = [st.values[min(i, len(st.values) - 1)] for st in doc.statements]
        if (now, now + new) not in pairs:
            pairs.append((now, now + new))
    who = sorted({p for r in runs for p in r.principals})
    c = Change(doc.name, doc.file, text.count("\n", 0, doc.span[0]) + 1, who, pairs[0][0],
               pairs[0][0] + new, [], decisions, doc.limit, kind="restore", source=doc, pairs=pairs,
               review=["make sure this was your own job. A stolen key trying doors looks the same in the logs"])
    c.added, c.within = new, within  # statement by statement: what the policy allowed before that run
    if doc.kind not in ("obj", "block"):
        c.notes.append("JSON has no comments, so list these under keep_actions in your config, or a later run may "
                       "remove them again")
    try:
        c.edits = add_statements(project, doc, new, known)
    except ValueError as err:
        c.blocked = str(err)
    size = max(len(json.dumps({"Version": "2012-10-17", "Statement": [s.to_json() for s in b]},
                              separators=(",", ":"))) for _, b in pairs)
    if size > doc.limit:
        c.blocked = f"the policy would be {size} characters, over the AWS limit of {doc.limit}"
    return c


def _verify(c: Change, late: dict):
    """What comes back was allowed before the earlier change, and makes the refused calls work."""
    total = {"proved": True, "counterexample": None, "reason": "", "ms": 0}
    denies = [s for s in c.after if s.effect == "Deny"]
    for statement, originals in zip(c.added, c.within):
        for original in originals:
            r = never_wider(original, [statement, *denies])
            total["ms"] += r["ms"]
            if not r["proved"]:
                total.update(proved=False, counterexample=r["counterexample"], reason=r["reason"])
                c.blocked = "it could not be proved that this was allowed before"
    c.proof = total
    wanted = {d.action for d in c.decisions}
    before = [s for originals in c.within for o in originals for s in o]
    requests = [{"action": a, "resource": r, "count": 1} for (who, a, r) in late
                if a in wanted and who in c.principals and allows(c.added, a, r)]
    answer = opa.evaluate("data.trimguard.replay", {"rbac": [], "cases": [
        {"before": [s.to_json() for s in before], "after": [s.to_json() for s in new], "requests": requests}
        for _, new in c.pairs]})
    c.replayed, c.broken = len(requests), answer["broken"]
    if c.broken:
        c.blocked = c.blocked or f"{len(c.broken)} of the refused calls would still be refused"
