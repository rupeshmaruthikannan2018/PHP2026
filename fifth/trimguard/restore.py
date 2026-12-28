"""After a merge: find work that is now refused, and give back exactly that permission.

Refused calls can also come from an intruder trying a stolen key, so nothing here is ever
marked as verified. A person has to recognise the job first.
"""
from __future__ import annotations

import itertools
import json
import time
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import catalog, dormant, gcp, k8s, opa, textfile
from .engine import ROLE_CLOUDS, Inputs, Result, model_of, read_usage, reread, usage_of
from .events import Usage
from .grants import named_statement
from .iam import Statement, allows, parse_policy, parse_statement
from .prove import never_wider, rbac_never_wider
from .refine import KEEP_SID, Change, Decision, Refiner, Skipped, add_statements, apply_edits
from .tfmodel import Project

RESTORED = "restored"
KINDS = ("rbac", "edit", "delete", "replace-managed", "grant", "role", "delete-grant")


@dataclass
class Removed:
    """What an earlier run took away, as its report.json tells it."""
    title: str
    owners: list
    principals: list
    originals: list = field(default_factory=list)  # list[list[Statement]], one per distinct instance
    until: str = ""  # end of the log that run had
    cloud: str = "aws"
    rules: list = field(default_factory=list)  # Kubernetes rules, as they were


def read_reports(path: Path) -> list[Removed]:
    """One report.json, or a folder that keeps the report of every run."""
    path = Path(path)
    files = sorted(f for f in path.rglob("*.json") if f.name not in ("timing.json", "advice.json") and
                   f.parent.name != "applied") if path.is_dir() else [path]
    if not files:
        raise ValueError(f"{path} holds no report.json")
    return [r for f in files for r in _read_report(f)]


def _read_report(path: Path) -> list[Removed]:
    try:
        data = textfile.load(path)
        gone = [Removed(c["title"], c["owners"], c["principals"],
                        [[parse_statement(s) for s in o] for o in c["originals"]], data["until"],
                        c.get("cloud", "aws"), c.get("rules") or [])
                for c in data["changes"] if not c["blocked"] and c["kind"] in KINDS]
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
    removed = [r for r in read_reports(report) if r.cloud in inputs.clouds]
    if not inputs.terraform:
        removed = [r for r in removed if r.cloud == "kubernetes"]
        inputs = replace(inputs, terraform=inputs.manifests, clouds=("kubernetes",))
    usage = read_usage(inputs) if "aws" in inputs.clouds else Usage()
    parts = {n: usage_of(n, inputs) for n in ROLE_CLOUDS if n in inputs.clouds}
    state = textfile.load(inputs.state) if inputs.state else None
    found = inputs.gcp_project or (gcp.main_project(parts["gcp"]) if "gcp" in parts else "")
    project = Project(inputs.terraform, state, inputs.account, inputs.region, found)
    usage.adopt(project.principals)
    refiner = Refiner(project, usage, None, inputs.settings)
    docs = {addr: d for d in project.documents.values() for addr in d.owners}
    since = min((r.until for r in removed if r.cloud == "aws"), default="")
    late = {k: when for k, when in usage.refused.items() if when > since}
    if usage.events:
        log(f"{len(late)} different calls were refused after {since[:10] or 'the log began'}")
    policies = defaultdict(list)  # the same policy can have been trimmed more than once
    for r in removed:
        if r.cloud == "aws":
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
    given = dormant.lift(project, usage)
    models = {n: model_of(n, project, u) for n, u in parts.items()}
    for name, model in models.items():
        more, held = _roles(model, [r for r in removed if r.cloud == name], parts[name])
        changes += more
        skipped += held
    cluster, audit = None, k8s.AuditUsage()
    if inputs.manifests and inputs.k8s_audit and "kubernetes" in inputs.clouds:
        cluster, audit = k8s.Cluster(inputs.manifests), k8s.read_audit(inputs.k8s_audit)
        more, held = k8s.give_back(cluster, audit, [(r.title, r.owners[0], r.rules, r.principals, r.until)
                                                    for r in removed if r.cloud == "kubernetes" and r.rules and r.owners])
        changes += more
        skipped += held
    texts = {**project.texts, **(cluster.texts if cluster else {})}
    reread(inputs, project, cluster, changes, texts)
    for c in changes:
        if not c.blocked and c.cloud == "aws":
            _verify(c, late)
        elif not c.blocked and c.cloud == "kubernetes":
            _verify_rbac(c)
        elif not c.blocked:
            _verify_role(c, models[c.cloud])
    changes += given
    files = apply_edits(texts, [e for c in changes if not c.blocked for e in c.edits])
    log(f"{sum(not c.blocked for c in changes)} policies need something back" + (
        f", {len(late) - len(matched)} refused AWS calls have nothing to do with the earlier change" if usage.events else ""))
    stats = {"events": usage.events + audit.events + sum(u.events for u in parts.values()),
             "days": round(max(u.days for u in [usage, audit, *parts.values()]), 1), "refused": len(late), "matched": len(matched)}
    result = Result(Path(inputs.terraform).resolve(), changes, skipped, [], [], [], files,
                    {f: texts[f] for f in files}, [], [], stats, kind="restore",
                    timing={"all": round(time.perf_counter() - started, 2)})
    return result


def _change(project, doc, runs, new, within, decisions, known) -> Change:
    text = project.texts[doc.file]
    if doc.kind not in ("obj", "block"):  # JSON has no comments, so the statement id tells later runs to leave it alone
        taken = {v.sid for st in doc.statements for v in st.values}
        free = (sid for i in itertools.count(1) if (sid := f"{KEEP_SID}{i}") not in taken)
        new = [replace(s, sid=next(free)) for s in new]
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
    total = {"proved": True, "counterexample": None, "reason": ""}
    denies = [s for s in c.after if s.effect == "Deny"]
    for statement, originals in zip(c.added, c.within):
        for original in originals:
            r = never_wider(original, [statement, *denies])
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


def _verify_rbac(c: Change):
    """Nothing beyond the role as it was before the clean-up and as it is today, and every refused call works."""
    c.proof = rbac_never_wider([r for rules in c.within for r in rules] + c.before, c.after)
    if not c.proof["proved"]:
        c.blocked = "it could not be proved that this was allowed before"
    requests = [{"verb": a.verb, "group": a.group, "resource": a.resource, "name": a.name, "url": a.url}
                for a in c.refused]
    answer = opa.evaluate("data.trimguard.replay", {"cases": [], "rbac": [
        {"before": [r for rules in c.within for r in rules], "after": c.after, "requests": requests}]})
    c.replayed, c.broken = len(requests), answer["broken_rbac"]
    if c.broken:
        c.blocked = c.blocked or f"{len(c.broken)} of the refused calls would still be refused"


# ---- Google Cloud and Azure ----------------------------------------------------
def _roles(model, removed: list[Removed], usage) -> tuple[list[Change], list[Skipped]]:
    """Add refused permissions back to the custom role an earlier run wrote."""
    changes, skipped = [], []
    here = {r.row["address"]: r for r in model.roles.values() if r.row}
    groups = defaultdict(list)
    for r in removed:
        groups[tuple(r.owners)].append(r)
    held = defaultdict(set)
    for grant, statements, _ in model.view():
        for p in grant.principals:
            held[p] |= model.expand(statements)
    for owners, runs in groups.items():
        wanted, who = {}, set()
        for (p, a, _), when in sorted(usage.refused.items(), key=str):
            if a not in held[p] and any(p in r.principals and when > r.until and
                                        any(a in model.expand(o) for o in r.originals) for r in runs):
                wanted[a] = max(wanted.get(a, ""), when)
                who.add(p)
        if not wanted:
            continue
        role = next((here[o] for o in owners if o in here), None)
        if role is None or role.hold:
            why = role.hold if role else "the role it was in is not written in this code"
            skipped.append(Skipped(runs[-1].title, f"{', '.join(sorted(wanted))} is refused now, but {why}. Add it by "
                                                   "hand", cloud=model.cloud))
            continue
        after = []
        for i, plane in enumerate(role.planes):
            mine = [a for a in sorted(wanted) if i in _planes_of(model, a) and any(
                i < len(o) and a in model.expand(o[i]) for r in runs for o in [r.originals])]
            allow = [a for s in plane if s.effect == "Allow" for a in s.actions]
            minus = [a for s in plane if s.effect == "Deny" for a in s.actions]
            after.append(tuple(named_statement([*allow, *mine], minus, i)) if mine else plane)
        block = role.row["block"]
        c = Change(f"{role.row['address']} ({role.title})", block.file, role.row["line"], sorted(who), [], [], [],
                   [Decision(a, RESTORED, "refused after the change", 1, w) for a, w in sorted(wanted.items())], 0,
                   kind="role", cloud=model.cloud, source=role,
                   review=["make sure this was your own job. A stolen key trying doors looks the same in the logs"])
        c.pairs = [(list(old), list(new)) for old, new in zip(role.planes, after)]
        c.before, c.after = ([s for pair in c.pairs for s in pair[k]] for k in (0, 1))
        c.added, c.within = named_statement(sorted(wanted)), [r.originals for r in runs]
        try:
            c.edits = model.write_custom(role, tuple(after), sorted(wanted))
        except (ValueError, KeyError) as err:
            c.blocked = f"it cannot be written back: {err}"
        changes.append(c)
    return changes, skipped


def _planes_of(model, name: str) -> tuple:
    from . import azure
    return azure.planes_of(name) if model.cloud == "azure" else (0,)


def _verify_role(c: Change, model):
    """Nothing beyond the original role and what the role holds today, and every refused call works."""
    c.proof = {"proved": True, "counterexample": None, "reason": ""}
    for i, (now, new) in enumerate(c.pairs):
        # Subtractions are part of each role alone, so compare with one earlier role at a time.
        tries = [never_wider([*o[i], *(s for s in now if s.effect == "Allow")], new)
                 for o in c.within if i < len(o)] or [never_wider(now, new)]
        if not any(t["proved"] for t in tries):
            c.proof = tries[0]
            c.blocked = "it could not be proved that this was allowed before"
    refused = [d.action for d in c.decisions]
    c.replayed = len(refused)
    c.broken = [a for a in refused if a not in model.expand(c.after)]
    if c.broken:
        c.blocked = c.blocked or f"{len(c.broken)} of the refused calls would still be refused"
