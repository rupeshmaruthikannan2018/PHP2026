"""The whole run: read, judge, rewrite, verify, report."""
from __future__ import annotations

import json
import shutil
import tempfile
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from . import (
    age,
    awscheck,
    azure,
    catalog,
    decisions,
    dormant,
    doubt,
    envs,
    gcp,
    grants,
    graph,
    harden,
    history,
    k8s,
    live,
    opa,
    others,
    owners,
    render,
    repair,
    textfile,
    visibility,
    waits,
)
from .events import Usage, read_logs
from .iam import as_list, expand
from .prove import never_wider, rbac_never_wider
from .refine import BLIND, Refiner, Settings, Skipped, apply_edits
from .tfmodel import Project, in_json, plain

CLOUDS = ("aws", "gcp", "azure", "kubernetes")
ROLE_CLOUDS = {"gcp": gcp, "azure": azure}


@dataclass
class Part:
    """One cloud that works with roles and grants."""
    module: object
    usage: Usage
    model: grants.Model | None = None
    coverage: object = None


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
    clouds: tuple = CLOUDS
    gcp_logs: object = None  # a file, a folder, or a list of them
    azure_logs: object = None
    evidence: list = field(default_factory=list)  # JSON files with what a cloud itself knows about usage
    gcp_project: str = ""
    var_files: list = field(default_factory=list)  # one for each place the code runs in; empty means look for them
    workspaces: list = field(default_factory=list)
    fix: list = field(default_factory=list)  # rule ids to repair, or "all"
    only: set = field(default_factory=set)  # changes to make, by number or a part of their name. Empty means all
    quarantine: bool = False  # switch off identities nobody uses
    leave: set = field(default_factory=set)  # changes not to make
    decide: dict = field(default_factory=dict)  # decision -> changes it is about, to remember it for later runs
    render: bool = False  # write out Helm charts and Kustomize folders first
    values: list = field(default_factory=list)  # Helm values files
    namespace: str = ""
    needs: dict = field(default_factory=dict)  # identity -> permissions its program is known to need
    aws_check: bool = False  # ask the AWS policy simulator
    why: str = ""
    by: str = ""
    until: str = ""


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
    dormant: list = field(default_factory=list)  # identities the logs never show
    envs: tuple = ()  # the places the code runs in, see envs.py
    kind: str = "trim"  # or "restore"
    sources: list = field(default_factory=list)  # every file of code that was read
    settings: dict = field(default_factory=dict)
    timing: dict = field(default_factory=dict)  # kept apart: the same input gives the same report

    @property
    def accepted(self) -> list:
        return [c for c in self.changes if not c.blocked]


def load_last_accessed(path: Path | None) -> dict:
    """{principal ARN: [services]} or the raw output of get-service-last-accessed-details per ARN."""
    if not path:
        return {}
    out = {}
    for arn, value in textfile.load(path).items():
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


def usage_of(name: str, inputs: Inputs) -> Usage:
    """Usage in Google Cloud or Azure. Each cloud keeps its own history file beside the AWS one."""
    source = getattr(inputs, f"{name}_logs")
    usage = ROLE_CLOUDS[name].read(source, inputs.workers) if source else Usage()
    path = inputs.history and inputs.history.with_name(f"{name}-{inputs.history.name}")
    if path and source:
        if path.exists():
            usage = history.combine(history.load(path), usage, inputs.settings.forget_days)
        history.save(usage, path)
    return usage


def _evidence(inputs: Inputs) -> dict:
    """{cloud: [(path, content)]}, and under "live" what an account says about itself."""
    out = {"gcp": [], "azure": [], "live": [], "others": []}
    for path in inputs.evidence:
        try:
            doc = textfile.load(path)
        except ValueError as err:
            raise ValueError(f"{path} is not JSON: {err}") from None
        if live.knows(doc):
            out["live"].append((path, doc))
        if others.knows(doc):
            out["others"].append((path, doc))
        owner = "gcp" if gcp.knows(doc) else "azure" if azure.knows(doc) else None
        if owner is None and doc not in ([], {}) and not live.knows(doc) and not others.knows(doc):
            raise ValueError(f"{path} is not evidence this tool knows. See the list in the README")
        if owner:
            out[owner].append((path, doc))
    return out


def model_of(name: str, project: Project, usage: Usage, evidence=()):
    module = ROLE_CLOUDS[name]
    model = (gcp.GcpModel if name == "gcp" else azure.AzureModel)(project)
    if name == "azure":
        azure.adopt(usage, model)
    model.coverage = module.coverage(model, usage, evidence)
    return model


def read_code(inputs: Inputs, state, usage: Usage, others: dict) -> tuple[Project, envs.Found]:
    """The Terraform code, once for every place it runs in. `others` holds the usage in Google Cloud and Azure."""
    account = inputs.account or ("" if state else _account(usage))
    google = others.get("gcp")
    main = inputs.gcp_project or (gcp.main_project(google) if google else "")
    known = envs.places(inputs.terraform, inputs.var_files, inputs.workspaces)
    found = envs.find(inputs.terraform, known, account, bool(inputs.account), inputs.region, main, state, usage, google)
    usage.adopt(found.project.principals)
    return found.project, found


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
    aws = "aws" in inputs.clouds
    usage = read_usage(inputs) if aws else Usage()
    if inputs.history and aws and inputs.cloudtrail:
        history.save(usage, inputs.history)
    if usage.events:
        log(f"Read {usage.events:,} AWS events covering {usage.days:.0f} days")
    parts = {n: Part(m, usage_of(n, inputs)) for n, m in ROLE_CLOUDS.items() if n in inputs.clouds}
    for part in parts.values():
        if part.usage.events:
            log(f"Read {part.usage.events:,} {part.module.TITLE} events covering {part.usage.days:.0f} days")
    evidence = _evidence(inputs)
    lap("read logs")

    project = cluster = None
    if inputs.terraform:
        state = textfile.load(inputs.state) if inputs.state else None
        project, found = read_code(inputs, state, usage, {n: p.usage for n, p in parts.items()})
        log(f"Read {len(project.resources)} Terraform resources and {len(project.principals)} identities")
        if cfg.keep_tags:
            cfg = replace(cfg, keep_principals=[*cfg.keep_principals, *_tagged(project, cfg.keep_tags)])
    coverage = _coverage(inputs, project)
    lap("read terraform")

    changes, skipped, notes = [], [], []
    for name, part in parts.items() if project else ():
        part.model = model_of(name, project, part.usage, evidence[name])
        notes += part.model.notes
        if part.usage.events:
            roles = grants.RoleRefiner(part.model, part.usage, part.model.coverage, cfg).run()
            changes += roles.changes
            skipped += _of(name, roles.skipped)
    if project and inputs.cloudtrail and aws:
        refiner = Refiner(project, usage, coverage, cfg).run()
        changes += refiner.changes
        skipped += refiner.skipped
    audit = k8s.AuditUsage()
    policy = k8s.AuditPolicy(inputs.audit_policy)
    if inputs.manifests and "kubernetes" in inputs.clouds:
        with tempfile.TemporaryDirectory() as tmp:
            made, taken = render.render(inputs.manifests, Path(tmp), inputs.values, inputs.namespace) if inputs.render else ({}, ())
            cluster = k8s.Cluster(inputs.manifests, made, taken)
        notes += cluster.notes
        if inputs.k8s_audit:
            audit = k8s.read_audit(inputs.k8s_audit)
            log(f"Read {audit.events:,} Kubernetes audit events covering {audit.days:.0f} days")
            rbac = k8s.RbacRefiner(cluster, audit, policy, cfg).run()
            changes += rbac.changes
            skipped += _of("kubernetes", rbac.skipped)
    if cluster:
        whose = {id(c) for c in changes if c.cloud == "kubernetes"}
        mine, held = cluster.by_hand([c for c in changes if id(c) in whose])
        changes = [c for c in changes if id(c) not in whose] + mine
        skipped += _of("kubernetes", held)
    if project:
        notes += project.notes
        notes += [f"{x}: this code also runs there according to the logs, so that use was counted too" for x in found.joined]
    usages = {"aws": usage, "kubernetes": audit, **{n: p.usage for n, p in parts.items()}}
    notes += doubt.weigh(project, cluster, changes, usages, not coverage.assumed, cfg)
    notes += live.compare(evidence["live"], project, cluster, changes)
    notes += others.compare(evidence["others"], changes) + others.declared(inputs.needs, changes)
    lap("find unused")

    texts = {**(project.texts if project else {}), **(cluster.texts if cluster else {})}
    reread(inputs, project, cluster, changes, texts)
    lap("write and re-read")
    for c in changes:
        c.proof = _prove(c)
    lap("prove")
    _replay(changes, usage, audit, parts)
    lap("replay in OPA")
    if inputs.aws_check:
        log(awscheck.check(changes, usage))
        lap("ask AWS")
    _backtest(project, cluster, usage, audit, coverage, policy, cfg, changes)
    for part in parts.values():
        _backtest_roles(part, cfg, changes)
    lap("back-test")

    models = [p.model for p in parts.values() if p.model]
    shown = project if aws else None
    before = graph.attack_paths(graph.build(graph.View(shown, cluster, (), models), cfg))
    known = {(p["start"], p["goal"]) for p in before}
    after = graph.attack_paths(graph.build(graph.View(shown, cluster, changes, models), cfg))
    fresh = [p for p in after if (p["start"], p["goal"]) not in known]
    lap("graph")

    judge = lambda code, pods: _findings(code, pods, audit, changes, inputs)
    findings = judge(project, cluster)
    if project and inputs.cloudtrail and aws:
        extra, held = harden.buckets(project, usage, coverage, findings, cfg.min_days)
        changes += extra
        skipped += held
    repairs = opa.evaluate("data.trimguard.misconfig.repairs", {}, inputs.policy_dirs)
    for f in findings:
        f["repair"] = f["id"] in repairs
    if inputs.fix:
        extra, held = repair.propose(project, cluster, findings, repairs, inputs.fix)
        repair.verify(extra, findings, project, cluster, textfile.load(inputs.state) if inputs.state else None, judge)
        changes += extra
        skipped += held
    idle = dormant.find(project, usage, coverage, parts, cfg) if project else []
    notes += age.doubt(inputs, project, cluster, changes, idle, {
        "aws": usage.end if usage.events else "", "kubernetes": audit.end if audit.events else "",
        **{n: p.usage.end for n, p in parts.items() if p.usage.events}}, usage.born)
    if inputs.quarantine:
        extra, held = dormant.quarantine(project, idle, textfile.load(inputs.state) if inputs.state else None)
        changes += extra
        skipped += held
    for c in changes if project else ():
        c.review += [waits.give(f"the same code also runs as {x}, and the logs show nothing from there. Add those logs", f"logs of {x}")
                     for x in found.quiet if c.cloud != "kubernetes"]
    warnings = _gate(changes, fresh, inputs.policy_dirs)
    home = Path(inputs.terraform or inputs.manifests)
    for word, wanted in inputs.decide.items():
        decisions.record(home, _picked(changes, wanted), word, inputs.why, inputs.by, inputs.until)
    decisions.recall(decisions.read(home), changes, cfg.min_days)
    notes += decisions.given_back(texts, max(u.end for u in usages.values()), cfg.min_days)
    _choose(changes, inputs.only, inputs.leave)
    if inputs.verified_only:
        for c in changes:
            if c.tier == "review" and not c.blocked:
                c.blocked = "left out because it needs a person's judgement: " + c.review[0]
    if wrong := settle(inputs, project, cluster, changes, texts):
        for c in changes:
            c.blocked = c.blocked or f"the chosen changes do not hold up as a whole: {wrong}"
    lap("check the result as a whole")
    if inputs.quarantine or any(c.blocked for c in changes):
        after = graph.attack_paths(graph.build(graph.View(shown, cluster, changes, models), cfg))
    lap("policy checks")
    for f in findings:
        f["fixed"] = f.get("fixed") or any(f in c.source.findings for c in changes if not c.blocked
                                           and getattr(c.source, "kind", "") == "repair")

    owners.tag(changes, project, cluster)
    files = apply_edits(texts, [e for c in changes if not c.blocked for e in c.edits])
    root = Path(inputs.terraform or inputs.manifests).resolve()
    return Result(root, changes, skipped, findings, warnings, notes, files, {f: texts[f] for f in files},
                  before, after, _stats(changes, usage, audit, before, after, project, parts),
                  coverage.source, max([usage.end, *(p.usage.end for p in parts.values())]), dormant=idle, timing=timing,
                  sources=list(texts), settings=cfg.shown(),
                  envs=(project.given[3], *project.given[4]) if project else ())


def _of(cloud: str, items: list) -> list:
    for x in items:
        x.cloud = cloud
    return items


def _tagged(project, wanted: dict) -> list[str]:
    """Identities that carry a tag which says to leave them alone."""
    def hit(tags):
        return any(str(k).lower() == str(name).lower() and str(v).lower() in {str(x).lower() for x in as_list(values)}
                   for k, v in (tags or {}).items() for name, values in wanted.items())
    return [a for a, p in project.principals.items() if hit(p.tags)] + [
        r["module"]._computed(r["type"], r["address"], "principal_id", r["block"], r["scope"]) for r in project.resources
        if r["type"] == "azurerm_user_assigned_identity" and hit(r["values"].get("tags"))]


def _account(usage: Usage) -> str:
    seen = Counter(p.split(":")[4] for p, _, _ in usage.seen if p.count(":") >= 5)
    return seen.most_common(1)[0][0] if seen else ""


# ---- checks --------------------------------------------------------------------
def _same(a: list, b: list) -> bool:
    def norm(statements):
        return sorted((s.effect, sorted(x.lower() for x in s.actions), sorted(s.not_actions), sorted(s.resources),
                       sorted(s.not_resources), s.condition) for s in statements)
    return norm(a) == norm(b)


def _choose(changes, only: set, leave: set):
    """Leave out what the user did not choose. The numbers are those of the report."""
    yes, no = ({id(c) for c in _picked(changes, x)} for x in (only, leave))
    for c in changes:
        if not c.blocked and (only and id(c) not in yes or id(c) in no):
            c.blocked, c.chosen = "you did not choose it", False


def _picked(changes, wanted: set) -> list:
    """The changes with these numbers, or with these words in their name."""
    hit = lambda i, c: {w for w in wanted if w == str(i) or not w.isdigit() and w.lower() in c.title.lower()}
    found = [(c, hit(i, c)) for i, c in enumerate(changes, 1)]
    if missing := wanted - {w for _, h in found for w in h}:
        raise ValueError(f"no change is called {', '.join(sorted(missing))}. The report numbers them from 1 to {len(changes)}")
    return [c for c, h in found if h]


def reread(inputs, project, cluster, changes, texts):
    """Write the edits to a scratch copy, read that copy back, and make sure it says what was planned.

    From here on the checks use the policy as read from the new file, not the one held in memory.
    """
    for c in changes:
        text = getattr(c.source, "kind", "") == "string" and c.kind != "delete"  # only a quoted policy can be swapped
        if not c.blocked and not text and any(in_json(e.file) for e in c.edits):
            c.blocked = "it is written in Terraform's JSON form, which this tool reads but does not edit"
    live = [c for c in changes if not c.blocked]
    if not live:
        return
    with tempfile.TemporaryDirectory() as tmp:
        for part, source in (("aws", project), ("gcp", project), ("azure", project), ("kubernetes", cluster)):
            mine = [c for c in live if c.cloud == part]
            if not mine or source is None:
                continue
            root = source.root
            top = common_root(root, [e.file for c in mine for e in c.edits] + list(source.texts))
            copy = Path(tmp) / part
            shutil.copytree(top, copy, ignore=shutil.ignore_patterns(".terraform", ".git", "*.tfstate*", "*.zip"))
            for f, text in apply_edits(texts, [e for c in mine for e in c.edits]).items():
                textfile.write(copy / Path(f).relative_to(top), text)
            where = copy / root.relative_to(top)
            try:
                if part != "kubernetes":
                    state = textfile.load(inputs.state) if inputs.state else None
                    again = project.again(where, state)
                    if part == "aws":
                        _check_aws(again, mine)
                    else:
                        grants.check(model_of(part, again, Usage()), mine)
                else:
                    _check_k8s(k8s.Cluster(where), mine)
            except (ValueError, OSError) as err:
                for c in mine:
                    c.blocked = f"the edited files could not be read back: {err}"


def settle(inputs, project, cluster, changes, texts) -> str:
    """The last look: every chosen edit in one copy, read back as a whole. Returns what is wrong, or nothing.

    The checks before this one look at each change alone, and before some were left out or added.
    """
    from . import guard  # it builds on this module
    live = [c for c in changes if not c.blocked]
    if not live:
        return ""
    state = textfile.load(inputs.state) if inputs.state else None
    try:
        new = apply_edits(texts, [e for c in live for e in c.edits])
        with tempfile.TemporaryDirectory() as tmp:
            code = repair.reread(project, new, Path(tmp) / "tf", lambda p: project.again(p, state)) if project else None
            pods = repair.reread(cluster, new, Path(tmp) / "k8s", k8s.Cluster) if cluster else None
            for part, kinds in (("aws", ("edit", "delete", "replace-managed")), ("gcp", grants.KINDS), ("azure", grants.KINDS),
                                ("kubernetes", ("rbac",))):
                mine = [replace(c, blocked="") for c in live if c.cloud == part and c.kind in kinds]
                if not mine:
                    continue
                if part == "aws":
                    _check_aws(code, mine)
                elif part == "kubernetes":
                    _check_k8s(pods, mine)
                else:
                    grants.check(model_of(part, code, Usage()), mine)
                if wrong := next((c for c in mine if c.blocked), None):
                    return f"{wrong.title}: {wrong.blocked}"
            more = guard.widened(project, code, cluster, pods, inputs.clouds)
    except (ValueError, OSError) as err:
        return f"the edited files could not be read back: {err}"
    return f"together they would allow something new: {more[0]}" if more else ""


def common_root(root: Path, files) -> Path:
    top = root
    while not all(Path(f).is_relative_to(top) for f in files):
        top = top.parent
    return top


def _check_aws(again: Project, changes):
    docs = {addr: d for d in again.documents.values() for addr in d.owners}
    for c in changes:
        if c.kind == "delete":
            left = {*docs, *(a.address for a in again.managed)}
            gone = [a for a in c.source.owners if a in left]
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
        planned = []  # what differs between places can be gone, so two of them may now read the same
        for _, new in c.pairs:
            if new not in planned:
                planned.append(new)
        if len(found) != len(planned) or not all(map(_same, found, planned)):
            c.blocked = "the edited file does not say what was planned"
            continue
        c.pairs = [(old, found[planned.index(new)]) for old, new in c.pairs]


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
    total = {"proved": True, "counterexample": None, "reason": ""}
    for old, new in c.pairs:
        r = never_wider(old, new)
        if not r["proved"]:
            return r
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


def _replay(changes, usage, audit, parts=None):
    aws = [c for c in changes if c.cloud == "aws"]
    roles = [c for c in changes if parts and c.cloud in parts]
    rbac = [c for c in changes if c.kind == "rbac"]
    index = _index(usage)
    cases = [{"before": [s.to_json() for old, _ in c.pairs for s in old],
              "after": [s.to_json() for _, new in c.pairs for s in new],
              "requests": [r for p in c.principals for r in index.get(p, [])]} for c in aws]
    rules = [{"before": c.before, "after": c.after, "requests": _rbac_requests(audit, c.principals)}
             for c in rbac]
    planes = [(c, case) for c in roles for case in _role_cases(c, parts[c.cloud])]
    answer = opa.evaluate("data.trimguard.replay", {"cases": cases, "rbac": rules, "roles": [x for _, x in planes]})
    for group, key in ((aws, "broken"), (rbac, "broken_rbac"), ([c for c, _ in planes], "broken_roles")):
        for b in answer[key]:
            group[b.pop("case")].broken.append(b)
    for c, case in [*zip(aws + rbac, cases + rules), *planes]:
        c.replayed += len(case["requests"])


def _role_cases(c, part) -> list[dict]:
    """One case per plane. Plain names go into a set, so that thousands of them are checked at once."""
    def split(statements):
        allow = [a.lower() for s in statements if s.effect == "Allow" for a in s.actions]
        return {"names": {a: True for a in allow if "*" not in a}, "patterns": [a for a in allow if "*" in a],
                "except": [a.lower() for s in statements if s.effect == "Deny" for a in s.actions]}
    calls = Counter()
    for (p, a, _), n in part.usage.seen.items():
        if p in c.principals:
            calls[a] += n
    out = []
    for i, (old, new) in enumerate(c.pairs):
        mine = [a for a in sorted(calls) if c.cloud == "gcp" or i in (azure.planes_of(a) or (0,))]
        out.append({"before": split(old), "after": split(new),
                    "requests": [{"action": a, "key": a.lower(), "count": calls[a]} for a in mine] if old else []})
    return out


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
            missed = sorted({a for a, r in late if any(s.effect == "Allow" and s.matches(a, r) for s in c.everywhere(0))
                             and not any(s.effect == "Allow" and s.matches(a, r) for s in then.everywhere(1))})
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


def _backtest_roles(part, cfg, changes, share=0.8):
    """The same question for clouds that grant roles."""
    mine = [c for c in changes if c.cloud == part.module.NAME]
    if not mine or part.usage.days <= 1:
        return
    start = datetime.fromisoformat(part.usage.start.replace("Z", "+00:00"))
    cut = (start + timedelta(days=part.usage.days * share)).strftime("%Y-%m-%dT%H:%M:%SZ")
    now = part.model.coverage
    # What the cloud itself reports covers the whole time, so it may not help a run in the past.
    past = replace(now, usage=part.usage.before(cut), **({"insights": {}} if part.module is gcp else {}))
    part.model.coverage = past
    quiet = Settings(**{**cfg.__dict__, "min_days": 0})
    olds = {c.title: c for c in grants.RoleRefiner(part.model, past.usage, past, quiet).run().changes}
    part.model.coverage = now
    for c in mine:
        if c.title in olds:
            late = {a for (p, a, _), first in part.usage.first.items() if p in c.principals and first >= cut}
            missed = late & part.model.expand(c.before) - part.model.expand(olds[c.title].after)
            _judge_backtest(c, sorted(missed), cut)


def _judge_backtest(c, missed, cut):
    c.backtest = {"cutoff": cut[:10], "missed": missed}
    if missed:
        c.review.append(f"usage is still changing: a run on {cut[:10]} would have removed {', '.join(missed[:5])}, "
                        "which was used after that")


OWNERS = {"aws_": "aws", "google_": "gcp", "azurerm_": "azure", "azuread_": "azure"}


def _cloud_of(rtype: str) -> str:
    return next((c for prefix, c in OWNERS.items() if rtype.startswith(prefix)), "")


def _findings(project, cluster, audit, changes, inputs) -> list[dict]:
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
        for d in c.decisions if c.cloud == "aws" else ():
            if d.verdict == BLIND and catalog.canonical(d.action):
                kind, rtype = catalog.visibility(d.action)
                if kind == catalog.DATA_EVENT:
                    blind[rtype] += 1
    resources = [{"address": r["address"], "type": r["type"], "file": r["file"], "line": r["line"],
                  "values": r["values"], "trust": project.principals[r["values"]["arn"]].trust
                  if r["type"] == "aws_iam_role" and r["values"].get("arn") in project.principals else []}
                 for r in (project.resources if project else []) if _cloud_of(r["type"]) in inputs.clouds]
    types = {r["address"]: _cloud_of(r["type"]) for r in resources}
    data = json.loads(json.dumps({"resources": resources, "workloads": workloads, "blind_types": blind,
                                  "config": inputs.settings.rules()}, default=str))
    found = opa.evaluate("data.trimguard.misconfig.findings", data, inputs.policy_dirs)
    main = {(f["id"], f["target"], f.get("part")) for f in found}  # the same in every place the code runs is said once
    found = [f for f in found if f["target"] == plain(f["target"]) or (f["id"], plain(f["target"]), f.get("part")) not in main]
    for f in found:
        f["cloud"] = types.get(f["target"], "aws" if not cluster else "kubernetes")
    rank = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    return sorted(found, key=lambda f: (rank[f["severity"]], f["id"], f["target"], f["title"]))


def _gate(changes, fresh, extra) -> list[dict]:
    routes = []
    for c in changes:
        names = {graph.CLOUDS[c.cloud].node(p) if c.cloud in graph.CLOUDS else
                 graph.aws_node(p) if p.startswith("arn:") else graph.sa_node(*p.split(":")[2:4])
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


def _stats(changes, usage, audit, before, after, project, parts) -> dict:
    aws = [c for c in changes if c.kind in ("edit", "delete", "replace-managed") and not c.blocked]
    old = sum(len(_granted(c.before)) for c in aws)
    new = sum(len(_granted(c.after)) for c in aws)
    risky = lambda s: sum(1 for a in _granted(s) if catalog.canonical(a) and catalog.level(a) in "WP")
    totals = {"aws": (old, new, sum(risky(c.before) for c in aws), sum(risky(c.after) for c in aws))}
    for name, part in parts.items():
        mine = [c for c in changes if c.cloud == name and not c.blocked]
        sizes = [[part.model.expand(s) for c in mine for s in [getattr(c, side)]] for side in ("before", "after")]
        totals[name] = (*(sum(map(len, side)) for side in sizes),
                        *(sum(1 for x in side for a in x if part.model.is_write(a)) for side in sizes))
    clouds = {"aws": {"events": usage.events, "days": round(usage.days, 1)},
              "kubernetes": {"events": audit.events, "days": round(audit.days, 1)}}
    clouds.update({n: {"events": p.usage.events, "days": round(p.usage.days, 1),
                       "coverage": p.model.coverage.source if p.model else ""} for n, p in parts.items()})
    for name, numbers in totals.items():
        clouds[name].update(zip(("granted_before", "granted_after", "write_before", "write_after"), numbers))
    old, new, risk_old, risk_new = (sum(t[i] for t in totals.values()) for i in range(4))
    return {
        "clouds": {n: v for n, v in clouds.items() if v["events"]},
        "events": usage.events, "days": round(usage.days, 1), "audit_events": audit.events,
        "audit_days": round(audit.days, 1), "denied_ignored": usage.denied + audit.denied + sum(p.usage.denied for p in parts.values()),
        "identities": (len(project.principals) if project else 0)
        + sum(len({p for g in x.model.grants for p in g.principals}) for x in parts.values() if x.model),
        "granted_before": old, "granted_after": new,
        "write_before": risk_old, "write_after": risk_new,
        "paths_before": len(before), "paths_after": len(after),
        "admin_before": sum(p["admin"] for p in before), "admin_after": sum(p["admin"] for p in after),
        "internet_before": sum(p["internet"] for p in before), "internet_after": sum(p["internet"] for p in after)}


__all__ = ["Inputs", "Result", "Settings", "Skipped", "run"]
