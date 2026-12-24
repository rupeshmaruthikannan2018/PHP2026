"""The whole run: read, judge, rewrite, verify, report."""
from __future__ import annotations

import json
import shutil
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from . import catalog, graph, harden, history, k8s, opa, visibility
from .events import Usage, read_logs
from .iam import as_list, expand
from .prove import never_wider, rbac_never_wider
from .refine import BLIND, Refiner, Settings, Skipped, apply_edits
from .tfmodel import Project


@dataclass
class Inputs:
    terraform: Path | None = None
    cloudtrail: Path | None = None
    manifests: Path | None = None
    k8s_audit: Path | None = None
    state: Path | None = None
    trail: Path | None = None
    history: Path | None = None
    audit_policy: Path | None = None
    last_accessed: Path | None = None
    policy_dirs: list = field(default_factory=list)
    account: str = ""
    region: str = ""
    workers: int = 1
    settings: Settings = field(default_factory=Settings)
    verified_only: bool = False


@dataclass
class Result:
    root: Path
    changes: list
    skipped: list
    findings: list
    warnings: list
    notes: list
    files: dict  # path -> new text
    originals: dict  # path -> old text
    paths_before: list
    paths_after: list
    stats: dict
    coverage: str = ""
    until: str = ""  # the last moment the logs cover
    kind: str = "trim"  # or "restore"

    @property
    def accepted(self) -> list:
        return [c for c in self.changes if not c.blocked]


def load_last_accessed(path: Path | None) -> dict:
    """{principal ARN: [services]} or the raw output of get-service-last-accessed-details per ARN."""
    if not path:
        return {}
    out = {}
    for arn, value in json.loads(Path(path).read_text()).items():
        if isinstance(value, dict):
            value = [s["ServiceNamespace"] for s in value.get("ServicesLastAccessed", [])
                     if s.get("LastAuthenticated") or s.get("TotalAuthenticatedEntities")]
        out[arn] = set(value)
    return out


def read_usage(inputs: Inputs) -> Usage:
    """The logs, joined with what earlier runs remembered."""
    usage = read_logs(inputs.cloudtrail, inputs.workers) if inputs.cloudtrail else Usage()
    if inputs.history and inputs.history.exists():
        usage = history.combine(history.load(inputs.history), usage, inputs.settings.forget_days)
    return usage


def _coverage(inputs: Inputs, project: Project | None):
    if inputs.trail:
        return visibility.from_file(inputs.trail)
    for r in project.resources if project else []:
        if r["type"] == "aws_cloudtrail" and r["values"].get("enable_logging") is not False:
            return visibility.from_terraform(r["values"], r["address"])
    return visibility.Coverage.default()


def run(inputs: Inputs, log=lambda msg: None) -> Result:
    started = time.perf_counter()
    timing = {}

    def lap(name):
        nonlocal started
        timing[name] = round(time.perf_counter() - started, 2)
        started = time.perf_counter()

    cfg = inputs.settings
    cfg.last_accessed = cfg.last_accessed or load_last_accessed(inputs.last_accessed)
    opa.binary()  # fail before the long part
    usage = read_usage(inputs)
    if inputs.history:
        history.save(usage, inputs.history)
    log(f"Read {usage.events:,} AWS events covering {usage.days:.0f} days")
    lap("read logs")

    project = cluster = None
    if inputs.terraform:
        state = json.loads(inputs.state.read_text()) if inputs.state else None
        account = inputs.account or ("" if state else _account(usage))
        project = Project(inputs.terraform, state, account, inputs.region)
        usage.adopt(project.principals)
        log(f"Read {len(project.resources)} Terraform resources and {len(project.principals)} identities")
    coverage = _coverage(inputs, project)
    lap("read terraform")

    changes, skipped, notes = [], [], []
    if project and inputs.cloudtrail:
        refiner = Refiner(project, usage, coverage, cfg).run()
        changes += refiner.changes
        skipped += refiner.skipped
    audit = k8s.AuditUsage()
    policy = k8s.AuditPolicy(inputs.audit_policy)
    if inputs.manifests:
        cluster = k8s.Cluster(inputs.manifests)
        notes += cluster.notes
        if inputs.k8s_audit:
            audit = k8s.read_audit(inputs.k8s_audit)
            log(f"Read {audit.events:,} Kubernetes audit events covering {audit.days:.0f} days")
            rbac = k8s.RbacRefiner(cluster, audit, policy, cfg).run()
            changes += rbac.changes
            skipped += rbac.skipped
    notes += project.notes if project else []
    lap("find unused")

    texts = {**(project.texts if project else {}), **(cluster.texts if cluster else {})}
    reread(inputs, project, cluster, changes, texts)
    lap("write and re-read")
    for c in changes:
        c.proof = _prove(c)
    lap("prove")
    _replay(changes, usage, audit)
    lap("replay in OPA")
    _backtest(project, cluster, usage, audit, coverage, policy, cfg, changes)
    lap("back-test")

    before = graph.attack_paths(graph.build(graph.View(project, cluster), cfg.sensitive))
    known = {(p["start"], p["goal"]) for p in before}
    after = graph.attack_paths(graph.build(graph.View(project, cluster, changes), cfg.sensitive))
    fresh = [p for p in after if (p["start"], p["goal"]) not in known]
    lap("graph")

    findings = _findings(project, cluster, audit, changes)
    if project and inputs.cloudtrail:
        extra, held = harden.buckets(project, usage, coverage, findings, cfg.min_days)
        changes += extra
        skipped += held
        fixed = {c.title.removeprefix("Public access block for ") for c in extra}
        for f in findings:
            f["fixed"] = f["id"] == "S3_NO_PUBLIC_ACCESS_BLOCK" and f["target"] in fixed
    warnings = _gate(changes, fresh, inputs.policy_dirs)
    if inputs.verified_only:
        for c in changes:
            if c.tier == "review":
                c.blocked = "left out because it needs a person's judgement: " + c.review[0]
    if any(c.blocked for c in changes):
        after = graph.attack_paths(graph.build(graph.View(project, cluster, changes), cfg.sensitive))
    lap("policy checks")

    files = apply_edits(texts, [e for c in changes if not c.blocked for e in c.edits])
    log(f"{sum(not c.blocked for c in changes)} changes ready, {sum(bool(c.blocked) for c in changes)} blocked, "
        f"{len(skipped)} policies left alone")
    root = Path(inputs.terraform or inputs.manifests).resolve()
    return Result(root, changes, skipped, findings, warnings, notes, files, {f: texts[f] for f in files},
                  before, after, _stats(changes, usage, audit, before, after, timing, project), coverage.source,
                  usage.end)


def _account(usage: Usage) -> str:
    seen = Counter(p.split(":")[4] for p, _, _ in usage.seen if p.count(":") >= 5)
    return seen.most_common(1)[0][0] if seen else ""


# ---- checks --------------------------------------------------------------------
def _same(a: list, b: list) -> bool:
    def norm(statements):
        return sorted((s.effect, sorted(x.lower() for x in s.actions), sorted(s.not_actions), sorted(s.resources),
                       sorted(s.not_resources), s.condition) for s in statements)
    return norm(a) == norm(b)


def reread(inputs, project, cluster, changes, texts):
    """Write the edits to a scratch copy, read that copy back, and make sure it says what was planned.

    From here on the checks use the policy as read from the new file, not the one held in memory.
    """
    live = [c for c in changes if not c.blocked]
    if not live:
        return
    with tempfile.TemporaryDirectory() as tmp:
        for part, source in (("aws", project), ("k8s", cluster)):
            mine = [c for c in live if (c.kind == "rbac") == (part == "k8s")]
            if not mine or source is None:
                continue
            root = source.root
            top = _common_root(root, [e.file for c in mine for e in c.edits] + list(source.texts))
            copy = Path(tmp) / part
            shutil.copytree(top, copy, ignore=shutil.ignore_patterns(".terraform", ".git", "*.tfstate*", "*.zip"))
            for f, text in apply_edits(texts, [e for c in mine for e in c.edits]).items():
                (copy / Path(f).relative_to(top)).write_text(text, encoding="utf-8")
            where = copy / root.relative_to(top)
            try:
                if part == "aws":
                    state = json.loads(inputs.state.read_text()) if inputs.state else None
                    again = Project(where, state, project.account, project.region)
                    _check_aws(again, mine)
                else:
                    _check_k8s(k8s.Cluster(where), mine)
            except (ValueError, OSError) as err:
                for c in mine:
                    c.blocked = f"the edited files could not be read back: {err}"


def _common_root(root: Path, files) -> Path:
    top = root
    while not all(Path(f).is_relative_to(top) for f in files):
        top = top.parent
    return top


def _check_aws(again: Project, changes):
    docs = {addr: d for d in again.documents.values() for addr in d.owners}
    for c in changes:
        if c.kind == "delete":
            gone = [a for a in c.source.owners if a in docs]
            c.blocked = "the policy is still there after the edit" if gone else ""
            continue
        if c.kind == "replace-managed":
            kind = again.principals[c.source.principal].kind
            addr = c.source.address.replace(f"aws_iam_{kind}_policy_attachment.", f"aws_iam_{kind}_policy.")
            doc = docs.get(addr)
        else:
            doc = docs.get(next(iter(c.source.owners)))
        if doc is None or doc.hold:
            c.blocked = "the edited policy could not be read back"
            continue
        found = []
        for i in range(max((len(s.values) for s in doc.statements), default=0)):
            now = [s.values[min(i, len(s.values) - 1)] for s in doc.statements]
            if now not in found:
                found.append(now)
        planned = c.pairs
        if len(found) != len(planned) or not all(_same(a, b) for a, (_, b) in zip(found, planned)):
            c.blocked = "the edited file does not say what was planned"
            continue
        c.pairs = [(old, new) for (old, _), new in zip(planned, found)]


def _check_k8s(again: k8s.Cluster, changes):
    norm = lambda rules: sorted(json.dumps({k: sorted(as_list(v)) for k, v in r.items()}, sort_keys=True)
                                for r in rules)
    roles = {o.title: o for o in again.of("Role", "ClusterRole")}
    for c in changes:
        title = c.title if c.source.kind in ("Role", "ClusterRole") else f"ClusterRole/{c.source.name}-least-privilege"
        role = roles.get(title)
        if role is None or norm(role.raw.get("rules") or []) != norm(c.after):
            c.blocked = "the edited file does not say what was planned"


def _prove(c) -> dict:
    if c.kind == "rbac":
        return rbac_never_wider(c.before, c.after)
    total = {"proved": True, "counterexample": None, "reason": "", "ms": 0}
    for old, new in c.pairs:
        r = never_wider(old, new)
        total["ms"] += r["ms"]
        if not r["proved"]:
            return {**r, "ms": total["ms"]}
    return total



def _index(usage: Usage) -> dict:
    out = defaultdict(list)
    for (p, a, r), n in usage.seen.items():
        out[p].append({"action": a, "resource": None if r is None or r.startswith("instance-profile:") else r,
                       "count": n})
    return out


def _rbac_requests(audit, who) -> list[dict]:
    return [{"verb": a.verb, "group": a.group, "resource": a.resource, "name": a.name, "url": a.url}
            for a in audit.seen if a.user in who or set(who) & a.groups]


def _replay(changes, usage, audit):
    aws = [c for c in changes if c.kind != "rbac"]
    rbac = [c for c in changes if c.kind == "rbac"]
    index = _index(usage)
    cases = [{"before": [s.to_json() for old, _ in c.pairs for s in old],
              "after": [s.to_json() for _, new in c.pairs for s in new],
              "requests": [r for p in c.principals for r in index.get(p, [])]} for c in aws]
    rules = [{"before": c.before, "after": c.after, "requests": _rbac_requests(audit, c.principals)}
             for c in rbac]
    answer = opa.evaluate("data.trimguard.replay", {"cases": cases, "rbac": rules})
    for group, key in ((aws, "broken"), (rbac, "broken_rbac")):
        for b in answer[key]:
            group[b.pop("case")].broken.append(b)
    for c, case in zip(aws + rbac, cases + rules):
        c.replayed = len(case["requests"])


def _backtest(project, cluster, usage, audit, coverage, policy, cfg, changes, share=0.8):
    """Pretend to have run earlier: would the calls made since then still have worked?"""
    quiet = Settings(**{**cfg.__dict__, "min_days": 0})

    def cutoff(u):
        parse = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
        start = parse(u.start)
        return (start + timedelta(days=u.days * share)).strftime("%Y-%m-%dT%H:%M:%SZ")

    old_changes = {}
    if project and usage.days > 1:
        cut = cutoff(usage)
        old_changes = {c.title: c for c in Refiner(project, usage.before(cut), coverage, quiet).run().changes}
        for c in changes:
            if c.kind == "rbac" or c.title not in old_changes:
                continue
            then = old_changes[c.title]
            late = [(a, r) for (p, a, r), first in usage.first.items() if p in c.principals and first >= cut]
            missed = sorted({a for a, r in late if any(s.effect == "Allow" and s.matches(a, r) for s in c.before)
                             and not any(s.effect == "Allow" and s.matches(a, r) for s in then.after)})
            _judge_backtest(c, missed, cut)
    if cluster and audit.days > 1:
        cut = cutoff(audit)
        olds = {c.title: c for c in k8s.RbacRefiner(cluster, audit.before(cut), policy, quiet).run().changes}
        for c in changes:
            if c.kind != "rbac" or c.title not in olds:
                continue
            missed = sorted({f"{a.verb} {a.resource or a.url}" for a, first in audit.first.items() if first >= cut
                             and a.user in c.principals and any(k8s.rule_allows(r, a) for r in c.before)
                             and not any(k8s.rule_allows(r, a) for r in olds[c.title].after)})
            _judge_backtest(c, missed, cut)


def _judge_backtest(c, missed, cut):
    c.backtest = {"cutoff": cut[:10], "missed": missed}
    if missed:
        c.review.append(f"usage is still changing: a run on {cut[:10]} would have removed {', '.join(missed[:5])}, "
                        "which was used after that")


def _findings(project, cluster, audit, changes) -> list[dict]:
    active = {a.user for a in audit.seen}
    workloads = []
    for o in cluster.objects if cluster else []:
        if o.kind in k8s.WORKLOADS:
            spec = k8s.pod_spec(o)
            sa = f"system:serviceaccount:{o.namespace}:{spec.get('serviceAccountName') or 'default'}"
            workloads.append({"address": o.title, "file": o.file, "line": o.line, "spec": spec,
                              "token_unused": audit.events > 0 and sa not in active
                              and spec.get("automountServiceAccountToken") is not False})
    blind = Counter()
    for c in changes:
        for d in c.decisions:
            if d.verdict == BLIND and catalog.canonical(d.action):
                kind, rtype = catalog.visibility(d.action)
                if kind == catalog.DATA_EVENT:
                    blind[rtype] += 1
    resources = [{"address": r["address"], "type": r["type"], "file": r["file"], "line": r["line"],
                  "values": r["values"], "trust": project.principals[r["values"]["arn"]].trust
                  if r["type"] == "aws_iam_role" and r["values"].get("arn") in project.principals else []}
                 for r in (project.resources if project else [])]
    data = json.loads(json.dumps({"resources": resources, "workloads": workloads, "blind_types": blind}, default=str))
    found = opa.evaluate("data.trimguard.misconfig.findings", data)
    rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    return sorted(found, key=lambda f: (rank[f["severity"]], f["id"], f["target"]))


def _gate(changes, fresh, extra) -> list[dict]:
    routes = []
    for c in changes:
        names = {graph.aws_node(p) if p.startswith("arn:") else graph.sa_node(*p.split(":")[2:4])
                 if p.startswith("system:serviceaccount:") else p for p in c.principals}
        routes += [{"change": c.title, "route": f"{p['start']} to {p['goal']}"} for p in fresh if p["start"] in names]
    data = {"new_escalations": routes, "changes": [{
        "title": c.title, "kind": c.kind, "tier": c.tier, "blocked": c.blocked, "proof": c.proof,
        "broken": getattr(c, "broken", []), "principals": c.principals, "file": c.file,
        "before": [s if isinstance(s, dict) else s.to_json() for s in c.before],
        "after": [s if isinstance(s, dict) else s.to_json() for s in c.after],
        "review": c.review} for c in changes]}
    verdict = opa.evaluate("data.trimguard.gates", data, extra)
    for d in verdict["deny"]:
        for c in changes:
            if c.title == d["change"] and not c.blocked:
                c.blocked = d["message"]
    return verdict["warn"]


def _granted(statements) -> set:
    return {a for s in statements if s.effect == "Allow" for a in expand(s)}


def _stats(changes, usage, audit, before, after, timing, project) -> dict:
    aws = [c for c in changes if c.kind in ("edit", "delete", "replace-managed") and not c.blocked]
    old = sum(len(_granted(c.before)) for c in aws)
    new = sum(len(_granted(c.after)) for c in aws)
    risky = lambda s: sum(1 for a in _granted(s) if catalog.canonical(a) and catalog.level(a) in "WP")
    return {
        "events": usage.events, "days": round(usage.days, 1), "audit_events": audit.events,
        "audit_days": round(audit.days, 1), "denied_ignored": usage.denied + audit.denied,
        "identities": len(project.principals) if project else 0,
        "granted_before": old, "granted_after": new,
        "write_before": sum(risky(c.before) for c in aws), "write_after": sum(risky(c.after) for c in aws),
        "paths_before": len(before), "paths_after": len(after),
        "admin_before": sum(p["admin"] for p in before), "admin_after": sum(p["admin"] for p in after),
        "internet_before": sum(p["internet"] for p in before), "internet_after": sum(p["internet"] for p in after),
        "seconds": timing}


__all__ = ["Inputs", "Result", "Settings", "Skipped", "run"]
