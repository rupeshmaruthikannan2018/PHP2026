"""Compare two versions of the code: does the newer one hand out access the older one did not?

A clean-up only lasts if the next change does not bring the permissions back. This needs no logs and no cloud account.
With logs it also says whether anybody was ever refused what is asked for.
"""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import tarfile
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

from . import catalog, engine, graph, k8s, marks, opa, textfile
from .events import Usage
from .grants import Grant
from .iam import Statement, as_list, canonical_condition, expand, parse_statement, rank, severe
from .pr import _plain
from .prove import never_wider, rbac_never_wider
from .repair import _key as finding_key
from .tfmodel import Project, is_unknown

STOP, LOOK = "stop", "look"
SHOWN = 8
_STRONG = re.compile(r"iampolicy|roleassignments|/\*$|actas|getaccesstoken|delete", re.I)


@dataclass
class Gain:
    """Something the new code allows and the old code does not."""
    level: str  # stop: ask before merging. look: a person should know
    kind: str  # access, trust, route, setting, unclear
    title: str
    detail: str
    who: list = field(default_factory=list)
    file: str = ""
    line: int = 0
    names: list = field(default_factory=list)  # new permissions
    evidence: str = ""
    accepted: str = ""

    def text(self) -> str:
        return f"{self.title}. {self.detail}"


@dataclass
class Verdict:
    base: str
    gains: list
    identities: int
    lost: int = 0  # identities that can do less than before
    notes: list = field(default_factory=list)

    @property
    def open(self) -> list:
        return [g for g in self.gains if not g.accepted]

    @property
    def stops(self) -> list:
        return [g for g in self.open if g.level == STOP]

    def data(self, top: Path) -> dict:
        def rel(f):
            return Path(f).relative_to(top).as_posix() if f and Path(f).is_relative_to(top) else f
        return {"kind": "guard", "base": self.base, "identities": self.identities, "with_less": self.lost,
                "verdict": STOP if self.stops else LOOK if self.open else "pass", "notes": self.notes,
                "gains": [{**asdict(g), "file": rel(g.file)} for g in self.gains]}


# ---- the older version ---------------------------------------------------------------
def _git(where: Path, *args) -> bytes:
    run = subprocess.run(["git", "-C", str(where), *args], capture_output=True)
    if run.returncode:
        raise ValueError(f"git {args[0]} failed: {run.stderr.decode(errors='replace').strip()[:300]}")
    return run.stdout


@contextmanager
def older(base: str, folders: dict, given: list, only: Path | None = None):
    """{option: folder} of the older version. `base` is a folder, or a branch, tag or commit of the repository.

    With `only`, nothing outside that folder of the repository is unpacked.
    """
    with TemporaryDirectory() as tmp:
        empty = Path(tmp) / "nothing"
        empty.mkdir()
        if Path(base).is_dir():
            top = Path(given[0]).resolve() if given else None
            root = Path(base).resolve()
            if top is None and len(folders) > 1:
                raise ValueError("--guard with a folder needs the new version as one folder too: trimguard NEW --guard OLD")
            pick = lambda f: root / f.resolve().relative_to(top) if top else root
        else:
            here = next(iter(folders.values()))
            here = here if here.is_dir() else here.parent
            if base.startswith("-"):
                raise ValueError(f"{base} is neither a folder nor a version in git")
            try:
                top = Path(_git(here, "rev-parse", "--show-toplevel").decode().strip()).resolve()
                commit = _git(here, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").decode().strip()
            except ValueError:
                raise ValueError(f"{base} is neither a folder nor a version git knows here. In a pipeline, fetch it first "
                                 "(fetch-depth: 0)") from None
            try:  # what others merged since the branch began is not a change of this branch
                commit = _git(here, "merge-base", commit, "HEAD").decode().strip()
            except ValueError:
                pass
            root = Path(tmp) / "older"
            root.mkdir()
            part = [only.resolve().relative_to(top).as_posix()] if only else []
            packed = _git(top, "archive", "--format=tar", commit, *part)
            with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
                tar.extractall(root, filter=_safe)
            pick = lambda f: root / f.resolve().relative_to(top)
        yield {k: p if (p := pick(f)).is_dir() else empty for k, f in folders.items()}


def _safe(member, path):
    try:
        return tarfile.data_filter(member, path)
    except tarfile.FilterError:  # a link that leaves the repository
        return None


# ---- what one version allows ------------------------------------------------------------
@dataclass
class Version:
    project: Project | None
    cluster: k8s.Cluster | None
    models: dict
    view: graph.View
    paths: list
    findings: list


def read(inputs, terraform, manifests, account="", light=False) -> Version:
    """`light` leaves out what only a comparison needs."""
    state = textfile.load(inputs.state) if inputs.state else None
    project = None
    if terraform:
        files = [Path(terraform) / os.path.relpath(f, inputs.terraform) for f in inputs.var_files]
        project, _ = engine.read_code(replace(inputs, terraform=Path(terraform), account=inputs.account or account,
                                              var_files=[f for f in files if f.exists()]), state, Usage(), {})
    cluster = k8s.Cluster(manifests) if manifests and "kubernetes" in inputs.clouds else None
    if light:
        return Version(project, cluster, {}, None, [], [])
    models = {n: engine.model_of(n, project, Usage()) for n in engine.ROLE_CLOUDS if project and n in inputs.clouds}
    view = graph.View(project if "aws" in inputs.clouds else None, cluster, (), list(models.values()))
    return Version(project, cluster, models, view, graph.attack_paths(graph.build(view, inputs.settings)),
                   engine._findings(project, cluster, k8s.AuditUsage(), [], inputs))


# ---- AWS --------------------------------------------------------------------------------
@lru_cache(None)
def _everything(service: str) -> frozenset:
    return frozenset(a for a in catalog.all_actions() if a.startswith(service + ":"))


def _short(names, limit=SHOWN) -> str:
    """The worst first. A whole AWS service is said as `s3:*`, not as its hundred actions."""
    held, order = set(names), {}
    for n in sorted(held, key=rank):
        service = n.split(":")[0]
        whole = ":" in n and len(_everything(service)) > 1 and _everything(service) <= held
        order.setdefault(f"{service}:*" if whole else n)
    names = list(order)
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def _unclear(statements) -> bool:
    return any(is_unknown(x) for s in statements for x in (*s.actions, *s.not_actions, *s.resources, *s.not_resources))


def new_access(old: list, new: list) -> list[tuple[Statement, set, dict]]:
    """[(statement, permissions it adds, proof)] for each new statement that reaches beyond the old policy."""
    if never_wider(old, new)["proved"]:
        return []
    denies = [s for s in new if s.effect == "Deny"]
    had = {a for s in old if s.effect == "Allow" for a in expand(s)}
    freed = {a for s in old if s.effect == "Deny" and s not in denies for a in expand(s)}
    out = []
    for s in new:
        if s.effect != "Allow":
            continue
        parts = [replace(s, actions=(a,)) for a in s.actions] if 1 < len(s.actions) <= 40 else [s]
        wide = [p for p in parts if not (r := never_wider(old, [p, *denies]))["proved"]]
        if wide:
            r = never_wider(old, [wide[0], *denies])
            names = {a for p in wide for a in expand(p)}
            out.append((replace(s, actions=tuple(x for p in wide for x in p.actions)), names - had or names & freed or names, r))
    return out


def _aws(old: Version, new: Version, usage) -> tuple[list[Gain], int, int]:
    gains, lost = [], 0
    if not new.view.project:
        return gains, 0, 0
    was = {p.arn: p for p in old.project.principals.values()}
    address = {p.address: p for p in old.project.principals.values()}
    found: dict = {}
    for arn, p in new.project.principals.items():
        before = was.get(arn) or address.get(p.address)
        held = old.view.statements[before.arn] if before else []
        now = new.view.statements[arn]
        row = new.project.resource(p.address)
        place = {"file": row["file"], "line": row["line"]}
        if held != now and never_wider(now, held)["proved"] is False:
            lost += 1
        fresh = [s for s in now if s not in held]
        if _unclear(fresh):
            gains.append(Gain(LOOK, "unclear", f"What {p.name} gets is only known to Terraform",
                              "Supply --state, or read this part yourself", [p.name], **place))
        for s, names, proof in new_access(held, now):
            key = (s.actions, s.not_actions, s.resources, s.not_resources, s.condition, before is None)
            entry = found.setdefault(key, {"who": [], "arns": [], "s": s, "names": set(), "proof": proof, "place": _where(
                new.project, p, s) or place, "new": before is None})
            entry["who"].append(p.name)
            entry["arns"].append(arn)
            entry["names"] |= names
        if before and before.boundary and p.boundary != before.boundary and (
                p.boundary is None or not never_wider(before.boundary, p.boundary)["proved"]):
            gains.append(Gain(STOP, "access", f"The permissions boundary of {p.name} is {'gone' if p.boundary is None else 'wider'}",
                              "It was the upper limit of what this identity may do", [p.name], **place))
        gains += _trust(before.trust if before else [], p, arn.split(":")[4], before is None, place)
    for e in found.values():
        gains.append(_access(e, usage))
    gains += _shared_with(old.project, new.project)
    return gains, len(new.project.principals), lost


def _where(project, p, s) -> dict | None:
    """The statement in the code that says this."""
    for doc in p.policies:
        for st in doc.statements:
            if any(set(s.actions) <= set(v.actions) and s.resources == v.resources for v in st.values):
                text = project.texts.get(doc.file, "")
                return {"file": doc.file, "line": text.count("\n", 0, st.start) + 1}
    return None


def _access(e: dict, usage) -> Gain:
    s, names = e["s"], e["names"]
    strong = sorted((a for a in names if severe(a)), key=rank)
    everything = "*" in s.actions or bool(s.not_actions)
    wide = not s.resources or "*" in s.resources
    what = "every action" if everything else _short(names)
    where = "everything" if wide else _short(s.resources, 4) if s.resources else "everything but " + _short(s.not_resources, 4)
    who = _short(e["who"], 5)
    title = f"{who} may do {what} on {where}"
    detail = "The identity is new, so all its access is" if e["new"] else "Not allowed before"
    if s.condition:
        detail += ", with a condition"
    if strong and not everything:
        detail += f". {_short(strong, 4)} can hand out access or destroy things"
    if not e["proof"]["counterexample"]:
        detail += ". The proof found no answer, so it counts as new"
    level = STOP if everything or strong and wide else LOOK
    return Gain(level, "access", title, detail, sorted(set(e["who"])), names=sorted(names, key=rank),
                evidence=_evidence(usage, e["arns"], names), **e["place"])


def _evidence(usage, who, names) -> str:
    """Did the logs ever show somebody being refused this?"""
    if usage is None or not usage.events:
        return ""
    asked = sorted({a for (p, a, _) in usage.refused if p in who and a in names})
    rest = len(names) - len(asked)
    if asked:
        return f"The logs show {_short(asked)} being refused, so a job does need it" + (
            f". Nothing shows a need for the other {rest}" if rest else "")
    return "The logs show no refused call that this would repair"


def _entries(trust: list) -> dict:
    """{(who, condition): readable} of everybody a trust policy lets in."""
    out = {}
    for s in trust:
        if s.get("Effect", "Allow") != "Allow":
            continue
        principal = s.get("Principal", {"all": "*"} if "NotPrincipal" in s else {})
        pairs = [("all", "*")] if principal in ("*", ["*"]) else [
            (k, str(v)) for k, vs in principal.items() for v in as_list(vs)] if isinstance(principal, dict) else [
            ("unknown", str(principal))]
        for pair in pairs:
            out[pair, canonical_condition(s.get("Condition")) or ""] = pair
    return out


def _trust(before: list, p, account: str, fresh: bool, place: dict) -> list[Gain]:
    old, out = _entries(before), []
    for (pair, condition), _ in _entries(p.trust).items():
        kind, name = pair
        if (pair, condition) in old or (pair, "") in old:
            continue
        everyone = name == "*"
        inside = kind == "AWS" and (name == account or f"::{account}:" in name)
        if kind == "Service" and fresh or inside and fresh:
            continue  # a new role has to trust somebody
        loose = not condition
        relaxed = loose and any(q == pair for q, _ in old)
        title = f"{'Anybody' if everyone else name} may act as {p.name}"
        detail = "The condition that limited this is gone" if relaxed else "Not trusted before" + (
            "" if loose else ", and only under a condition")
        outside = everyone or not inside and kind != "Service"
        out.append(Gain(STOP if relaxed or outside and loose else LOOK, "trust", title, detail, [p.name], **place))
    return out


def _policies(project) -> dict:
    """{address: (row, {who: statements})} of policies that sit on a resource and name who may use it."""
    out = {}
    for r in project.resources:
        if r["type"].startswith("aws_iam_"):
            continue
        for key in ("policy", "access_policy", "resource_policy"):
            raw = r["values"].get(key)
            if not isinstance(raw, str) or "Principal" not in raw:
                continue
            try:
                doc = json.loads(raw)
                who = defaultdict(list)
                for s in as_list(doc["Statement"]):
                    for (pair, _) in _entries([{**s, "Effect": "Allow"}]):
                        who[pair].append(parse_statement(s))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            out[r["address"]] = r, who
    return out


def _shared_with(old: Project, new: Project) -> list[Gain]:
    """Bucket, queue, key and other resource policies."""
    was, out = _policies(old), []
    for address, (row, who) in _policies(new).items():
        before = was.get(address, (None, {}))[1]
        for pair, statements in who.items():
            everyone = pair[1] == "*"
            held = [s for q, some in before.items() if q == pair or q[1] == "*" for s in some]
            mine = [*statements, *(s for q, some in who.items() if q != pair and q[1] == "*" for s in some if s.effect == "Deny")]
            for s, names, _ in new_access(held, mine):
                own = f":{new.account}:" in pair[1] or pair[1] == new.account or pair[0] == "Service"
                out.append(Gain(LOOK if own or s.condition else STOP, "access",
                                f"{address} lets {'everybody' if everyone else pair[1]} do {_short(names)}",
                                "Not allowed before" + (", with a condition" if s.condition else ""),
                                [pair[1]], row["file"], row["line"], sorted(names, key=rank)))
    return out


# ---- Google Cloud and Azure ----------------------------------------------------------------
def _held(model) -> dict:
    """{who: [(place, condition, permissions, row, role)]}, one entry for each grant as Terraform makes it."""
    out = defaultdict(list)
    for g in model.grants:
        for row in g.rows:
            one = model._grant([row])
            role = model.role(one.role)
            names = model.expand(role.statements) if role else None
            if role and role.row and not role.statements:
                names = None  # a list that only Terraform knows
            when = row["values"].get("condition")
            when = json.dumps(when, sort_keys=True, default=str) if when else ""
            for p in one.principals or ["?"]:
                out[p].append((_scope(model, row), when, names, row, one.role))
    return out


def _scope(model, row) -> str:
    if model.cloud == "azure":
        return str(row["values"].get("scope")).lower().rstrip("/")
    kind, target = model.scope(Grant([row]))
    v = row["values"]
    if kind == "project":
        return f"project:{str(v.get('project') or row['module'].top.gcp_project).removeprefix('projects/')}"
    if kind in ("folder", "organization"):
        return f"{kind}:{v.get(kind) or v.get('org_id')}"
    return f"project:{model.place(row)[0]}/{kind}:{target}"


def _inside(narrow: str, wide: str) -> bool:
    return narrow == wide or bool(wide) and narrow.startswith(wide + "/")


def _roles(old, new) -> tuple[list[Gain], int, int]:
    was, now, out, lost = _held(old), _held(new), [], 0
    for who, grants in now.items():
        label = "everybody" if who in ("allusers", "allauthenticatedusers") else new.label(who) if who != "?" else "somebody"
        merged = {}
        for place, condition, names, row, role in grants:
            before = [n for p, c, n, _, r in was.get(who, ()) if _inside(place, p) and c in ("", condition)]
            same = any(r == role and _inside(place, p) and c in ("", condition) for p, c, _, _, r in was.get(who, ()))
            at = {"file": row["file"], "line": row["line"]}
            if names is None or who == "?":
                if not same or _source(old, row) != _source(new, row):
                    out.append(Gain(LOOK, "unclear", f"What {label} gets through {row['address']} cannot be told from the code",
                                    f"The role is {role}. Read this part yourself", [label], **at))
                continue
            fresh = set(names).difference(*(n for n in before if n is not None))
            if fresh:
                entry = merged.setdefault((place, condition, role), (set(), at))
                entry[0].update(fresh)
        for (place, condition, role), (fresh, at) in merged.items():
            role_row = new.role(role)
            broad = role_row is not None and role_row.broad
            strong = [n for n in fresh if new.is_write(n) and _STRONG.search(n)]
            where = place.split("/", 1)[-1] if place.startswith("project:") and "/" in place else place
            out.append(Gain(STOP if broad or who in ("allusers", "allauthenticatedusers") else LOOK, "access",
                            f"{label} gets {len(fresh):,} new permissions on {where} through {role_row.title}",
                            f"Such as {_short(strong or fresh, 5)}" + (", with a condition" if condition else ""), [label],
                            names=sorted(fresh)[:400], **at))
        if any(n is not None and set(n) - set().union(*(m or () for p2, _, m, _, _ in grants if _inside(p, p2)))
               for p, _, n, _, _ in was.get(who, ())):
            lost += 1
    return out, len(now), lost


def _source(model, row) -> str:
    r = next((r for r in model.project.resources if r["address"] == row["address"]), None)
    return model.project.texts[r["block"].file][r["block"].start:r["block"].end] if r else ""


# ---- Kubernetes ---------------------------------------------------------------------------
def _bound(cluster) -> dict:
    out = defaultdict(list)
    for binding, role, name, subjects, scope in cluster.grants() if cluster else ():
        rules = (role.raw.get("rules") or []) if role else k8s.CLUSTER_ADMIN if name == "cluster-admin" else None
        for s in subjects:
            out[s].append((scope, rules, name, binding, role))
    return out


def _rbac(old, new) -> tuple[list[Gain], int, int]:
    was, now, out, lost = _bound(old), _bound(new), [], 0
    for who, grants in now.items():
        label = str(who[1]).removeprefix("system:serviceaccount:").replace(":", "/")
        reach = lambda some, scope: [r for sc, rules, *_ in some if sc in (None, scope) for r in rules or []]
        for scope, rules, name, binding, role in grants:
            where = f"in {scope}" if scope else "in the whole cluster"
            at = {"file": (role or binding).file, "line": (role or binding).line}
            if rules is None:
                if not any(n == name and sc in (None, scope) for sc, _, n, *_ in was.get(who, ())):
                    out.append(Gain(STOP if name in ("admin", "edit") and not scope else LOOK, "access",
                                    f"{label} gets the role {name} {where}", "Not bound before, and its rules are not in this code",
                                    [label], **at))
                continue
            held = reach(was.get(who, ()), scope)
            for rule in rules:
                parts = [{**rule, "verbs": [v]} for v in rule.get("verbs") or []]
                wide = [p for p in parts if not rbac_never_wider(held, [p])["proved"]]
                if not wide:
                    continue
                verbs = [p["verbs"][0] for p in wide]
                on = _short(rule.get("resources") or rule.get("nonResourceURLs") or [], 5)
                things = rule.get("resources") or rule.get("nonResourceURLs") or []
                strong = {"*", "escalate", "bind", "impersonate"} & set(verbs) or {"*", "secrets", "pods/exec"} & set(things)
                out.append(Gain(STOP if strong and not rule.get("resourceNames") and (not scope or "*" in verbs) else LOOK, "access",
                                f"{label} may {_short(verbs)} {on} {where}", "Not allowed before", [label],
                                names=[f"{v} {x}" for v in verbs for x in things], **at))
        if any(rules and not rbac_never_wider(reach(grants, sc), rules)["proved"] for sc, rules, *_ in was.get(who, ())):
            lost += 1
    return out, len(now), lost


# ---- all of it ------------------------------------------------------------------------------
def _routes(old: Version, new: Version) -> list[Gain]:
    known = {(p["start"], p["goal"]) for p in old.paths}
    out, seen = [], set()
    for p in new.paths:
        if (p["start"], p["goal"]) in known:
            continue
        # A route that only leads into another new route says the same thing again.
        steps = " -> ".join([p["start"], *(s["to"] for s in p["steps"])])
        last = (p["steps"][-1]["from"], p["goal"])
        if last in seen and not p["internet"]:
            continue
        seen.add(last)
        out.append(Gain(STOP, "route", f"New way from {p['start']} to {p['goal']}", f"{steps} ({p['steps'][-1]['how']})", [p["start"]]))
    return out


def _settings(old: Version, new: Version) -> list[Gain]:
    known = {finding_key(f) for f in old.findings}
    return [Gain(STOP if f["severity"] in ("critical", "high") else LOOK, "setting", f"{f['title']}: {f['target']}",
                 f"{f['severity'].capitalize()}. {f['fix']}", [], f["file"] or "", f["line"] or 0)
            for f in new.findings if finding_key(f) not in known]


def _notes(old: Project | None, new: Project | None) -> list[Gain]:
    """Access this tool cannot read. If that part is untouched, it is no news."""
    if not new:
        return []
    was = {r["address"]: _text(old, r) for r in old.resources}
    known, out = set(old.notes), []
    rows = {r["address"]: r for r in new.resources}
    for note in dict.fromkeys(new.notes):
        address = note.split(": ")[0]
        r = rows.get(address)
        if note in known and (r is None or was.get(address) == _text(new, r)):
            continue
        out.append(Gain(LOOK, "unclear", "Could not be judged", note, [], r["file"] if r else "", r["line"] if r else 0))
    return out


def _text(project, r) -> str:
    return project.texts[r["block"].file][r["block"].start:r["block"].end]


def run(inputs, base: str, given=(), log=lambda m: None) -> Verdict:
    opa.binary()
    folders = {k: Path(v) for k, v in (("terraform", inputs.terraform), ("manifests", inputs.manifests)) if v}
    usage = engine.read_usage(inputs) if inputs.cloudtrail or inputs.history else None
    account = engine._account(usage) if usage and not inputs.state else ""
    new = read(inputs, inputs.terraform, inputs.manifests, account)
    if usage and new.project:
        usage.adopt(new.project.principals)
    with older(base, folders, list(given)) as was:
        old = read(inputs, was.get("terraform"), was.get("manifests"), account)
        gains, many, lost = [], 0, 0
        parts = [_aws(old, new, usage)] if new.view.project else []
        parts += [_roles(old.models[n], m) for n, m in new.models.items()]
        parts += [_rbac(old.cluster, new.cluster)] if new.cluster else []
        for some, count, less in parts:
            gains, many, lost = gains + some, many + count, lost + less
        gains = _routes(old, new) + gains + _settings(old, new) + _notes(old.project, new.project)
    order = {STOP: 0, LOOK: 1}
    kinds = ("route", "trust", "access", "setting", "unclear")
    gains = sorted(gains, key=lambda g: (order[g.level], kinds.index(g.kind), g.title))
    notes = _accept(gains, inputs.settings)
    log(f"Compared with {base}: {len(new.project.resources) if new.project else 0} Terraform resources and {many} identities")
    return Verdict(base, gains, many, lost, notes)


def widened(old: Project | None, new: Project | None, was: k8s.Cluster | None, now: k8s.Cluster | None, clouds) -> list[str]:
    """What the newer code allows and the older one does not, over everything together. Used on this tool's own work."""
    aws = "aws" in clouds
    sides = [Version(p, c, {n: engine.model_of(n, p, Usage()) for n in engine.ROLE_CLOUDS if p and n in clouds},
                     graph.View(p if aws else None, c), [], []) for p, c in ((old, was), (new, now))]
    gains = _aws(*sides, None)[0] if new and aws else []
    for n in sides[1].models:
        gains += _roles(sides[0].models[n], sides[1].models[n])[0]
    gains += _rbac(was, now)[0] if now else []
    return [g.title for g in gains if g.kind != "unclear"]


def _accept(gains, settings) -> list[str]:
    """What the settings file says somebody has agreed to, until its date has passed."""
    notes = []
    for a in settings.accept:
        what = str(a.get("what") or "").strip()
        if not what:
            raise ValueError("every entry under accept needs a `what`: a part of the text of the finding")
        hits = [g for g in gains if what.lower() in g.title.lower()]
        if (until := marks.day(a.get("until"))) and until < settings.now():
            if hits:
                notes.append(f"the exception for {what} ended on {until}")
            continue
        for g in hits:
            g.accepted = f"accepted{f' until {until}' if until else ''}: {a.get('why') or 'no reason given'}"
    return notes


def markdown(v: Verdict, top: Path) -> str:
    """The text for a pull request or a job summary."""
    head = "This change grants nothing new" if not v.gains else "Nothing new is left to decide" if not v.open else \
        f"{len(v.stops)} thing{'s' * (len(v.stops) != 1)} to settle before merging" if v.stops else \
        f"{len(v.open)} new thing{'s' * (len(v.open) != 1)} to know about"
    out = [f"## TrimGuard: {head}", ""]
    if not v.gains:
        out += [f"Compared with `{_plain(v.base)}`, {v.identities} identities can do no more than before, no new route leads to "
                "administrator or sensitive data, and there are no new risky settings.", ""]
    if v.lost:
        out += [f"{v.lost} identit{'y' if v.lost == 1 else 'ies'} can do less than before.", ""]
    for title, some in (("Settle before merging", v.stops), ("Good to know", [g for g in v.open if g.level == LOOK]),
                        ("Accepted earlier", [g for g in v.gains if g.accepted])):
        if some:
            out += [f"### {title}", ""]
            for g in some[:60]:
                f = Path(g.file)
                at = f" (`{f.relative_to(top).as_posix() if f.is_relative_to(top) else f.name}:{g.line}`)" if g.file else ""
                out += [f"- **{_plain(g.title)}**{at}", f"  {_plain(g.detail)}"]
                out += [f"  {_plain(x)}" for x in (g.evidence, g.accepted) if x]
            out += [f"- and {len(some) - 60} more in guard.json"] if len(some) > 60 else []
            out.append("")
    out += [f"- {_plain(n)}" for n in v.notes]
    if v.open:
        out += ["", "To accept one of these, add it under `accept` in trimguard.yaml with an end date, "
                "or give the job a smaller permission."]
    return "\n".join(out) + "\n"


def plain(v: Verdict, top: Path) -> str:
    """The same for the screen, without the Markdown."""
    text = re.sub(r"\\([\\`*_\[\]<>|@#])", r"\1", markdown(v, top))
    return re.sub(r"\*\*|`|^#+ ", "", text, flags=re.M).rstrip()
