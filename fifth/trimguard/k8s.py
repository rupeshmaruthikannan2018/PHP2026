"""Kubernetes: read manifests and audit logs, and shrink RBAC roles to what was used."""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import logs, marks, textfile, waits
from .refine import ASSUMED, BLIND, KEEP, UNUSED, USED, Change, Decision, Edit, Settings, Skipped

WORKLOADS = {"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job", "CronJob", "Pod"}
# Resource names worth remembering. Pod names change on every rollout, these do not.
RESTORED = "restored"
NAMED = {"secrets", "configmaps", "serviceaccounts", "roles", "clusterroles", "leases"}
CLUSTER_ADMIN = [{"apiGroups": ["*"], "resources": ["*"], "verbs": ["*"]},
                 {"nonResourceURLs": ["*"], "verbs": ["*"]}]
# The kubelet API reached through nodes/proxy is not audited (Kubernetes RBAC good practices).
UNAUDITED = {("", "nodes/proxy")}
VERBS = ("get", "list", "watch", "create", "update", "patch", "delete", "deletecollection")
URL_VERBS = {"get", "post", "put", "patch", "delete", "head", "options"}
# Permissions that Kubernetes looks up while it handles another request. The log names only that other request.
INNER = {"bind", "escalate", "use", "approve", "sign", "attest"}
SUBRESOURCES = {
    "pods": ("attach", "binding", "ephemeralcontainers", "eviction", "exec", "log", "portforward", "proxy", "resize", "status"),
    "nodes": ("proxy", "status"), "services": ("proxy", "status"), "serviceaccounts": ("token",),
    "certificatesigningrequests": ("approval", "status"), "namespaces": ("finalize", "status")}


@dataclass(eq=False)
class Obj:
    kind: str
    name: str
    namespace: str
    raw: dict
    file: str
    node: object
    line: int
    listed: bool = False  # an item of a List, not a document of its own

    @property
    def title(self) -> str:
        return f"{self.kind}/{(self.namespace + '/') if self.namespace else ''}{self.name}"


@dataclass(frozen=True)
class Access:
    user: str
    groups: frozenset
    verb: str
    group: str
    resource: str  # "pods" or "pods/log"; "" for a plain URL
    namespace: str
    name: str
    url: str = ""


@dataclass
class AuditUsage:
    seen: Counter = field(default_factory=Counter)
    last: dict = field(default_factory=dict)
    first: dict = field(default_factory=dict)
    active: dict = field(default_factory=dict)  # user or group -> days on which it did something
    through: dict = field(default_factory=dict)  # (role, binding that let a request through) -> users, see _allowed_by
    events: int = 0
    refused: dict = field(default_factory=dict)  # Access -> last time it was refused
    denied: int = 0
    malformed: int = 0
    start: str = "9999"
    end: str = ""

    def before(self, cutoff):
        out = AuditUsage(events=self.events, start=self.start, end=cutoff)
        out.refused = {a: when for a, when in self.refused.items() if when < cutoff}
        for k, v in self.first.items():
            if v < cutoff:
                out.seen[k], out.first[k], out.last[k] = self.seen[k], v, min(self.last[k], cutoff)
        out.active = {p: some for p, days in self.active.items() if (some := {d for d in days if d < cutoff})}
        return out

    def since(self, moment: str) -> float:
        from .events import Usage
        return Usage(end=self.end).since(moment)

    @property
    def days(self) -> float:
        from .events import Usage
        return Usage(start=self.start, end=self.end).days


class Cluster:
    def __init__(self, root: Path, made: dict | None = None, taken=()):
        """`made`: files that Helm or Kustomize wrote -> what they are made from. The folders in `taken` are read through them only."""
        self.root, self.made = Path(root).resolve(), {str(k): v for k, v in (made or {}).items()}
        self.texts: dict[str, str] = {}
        self.objects: list[Obj] = []
        self.notes: list[str] = []
        own = sorted(p for p in self.root.rglob("*") if p.suffix in (".yaml", ".yml") and not any(p.is_relative_to(t) for t in taken))
        for f in [*own, *(made or {})]:
            text = textfile.read(f)
            if "{{" in text:
                self.notes.append(f"{f.name}: looks like a Helm template. Add --render, or render it first (helm template)")
                continue
            try:
                nodes = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
                docs = list(yaml.safe_load_all(text))
            except yaml.YAMLError as err:
                self.notes.append(f"{f.name}: not valid YAML ({str(err).splitlines()[0]})")
                continue
            self.texts[str(f)] = text
            for node, raw in zip(nodes, docs):
                self._read(f, node, raw)

    def _read(self, f: Path, node, raw, listed=False):
        if not isinstance(raw, dict) or "kind" not in raw:
            return
        kind = raw["kind"]
        if str(kind).endswith("List") and isinstance(raw.get("items"), list):  # what `kubectl get -o yaml` prints
            inside = next(v for k, v in node.value if k.value == "items")
            for n, r in zip(inside.value, raw["items"]):
                self._read(f, n, r, True)
            return
        meta = raw.get("metadata") or {}
        clusterwide = kind in ("ClusterRole", "ClusterRoleBinding", "Namespace", "PersistentVolume")
        self.objects.append(Obj(kind, str(meta.get("name", "")), "" if clusterwide else meta.get("namespace") or "default",
                                raw, str(f), node, node.start_mark.line + 1, listed))

    def by_hand(self, changes) -> tuple[list, list[Skipped]]:
        """Changes to what a chart makes cannot be written into the chart. They become advice, and the made files are let go."""
        stay, held = [], []
        for c in changes:
            origin = self.made.get(c.file)
            if origin is None:
                stay.append(c)
                continue
            from .prove import rbac_never_wider
            why = f"{origin.parent.name}/{origin.name} makes it, so it has to be changed there"
            doubts = f". Look first: {'; '.join(c.review)}" if c.review else ""
            proved = rbac_never_wider(c.before, c.after)["proved"]
            held.append(Skipped(c.title, why + (f". The logs support the smaller rules below, proved to allow nothing new{doubts}" if proved
                                                else ""), text=yaml.safe_dump({"rules": c.after}, sort_keys=False) if proved else ""))
        twice = {}
        for o in self.objects:
            if o.file in self.made:
                if twice.setdefault(o.title, o.raw) != o.raw:
                    raise ValueError(f"{o.title} is made more than once and differs. Choose one environment with --k8s FOLDER")
                o.file, o.line = str(self.made[o.file]), 1
        for f in self.made:
            self.texts.pop(f, None)
        return stay, held

    def of(self, *kinds):
        return [o for o in self.objects if o.kind in kinds]

    def role(self, ref: dict, namespace: str) -> Obj | None:
        for o in self.of(ref.get("kind", "")):
            if o.name == ref.get("name") and (o.kind == "ClusterRole" or o.namespace == namespace):
                return o
        return None

    def grants(self):
        """(binding, role object or None, role name, subjects, namespace scope or None)."""
        for b in self.of("RoleBinding", "ClusterRoleBinding"):
            ref = b.raw.get("roleRef") or {}
            scope = b.namespace if b.kind == "RoleBinding" else None
            subjects = []
            for s in b.raw.get("subjects") or []:
                if s.get("kind") == "ServiceAccount":
                    subjects.append(("User", f"system:serviceaccount:{s.get('namespace') or b.namespace}:{s['name']}"))
                else:
                    subjects.append((s.get("kind"), s.get("name")))
            yield b, self.role(ref, b.namespace), ref.get("name"), subjects, scope


def pod_spec(obj: Obj) -> dict:
    spec = obj.raw.get("spec") or {}
    if obj.kind == "Pod":
        return spec
    if obj.kind == "CronJob":
        spec = (spec.get("jobTemplate") or {}).get("spec") or {}
    return (spec.get("template") or {}).get("spec") or {}


def pod_labels(obj: Obj) -> dict:
    spec = obj.raw.get("spec") or {}
    if obj.kind == "Pod":
        return (obj.raw.get("metadata") or {}).get("labels") or {}
    if obj.kind == "CronJob":
        spec = (spec.get("jobTemplate") or {}).get("spec") or {}
    return ((spec.get("template") or {}).get("metadata") or {}).get("labels") or {}


# ---- audit log -----------------------------------------------------------------
def read_audit(source) -> AuditUsage:
    """One file, a folder, or a list of files."""
    files = []
    for s in map(Path, source if isinstance(source, list) else [source]):
        files += [s] if s.is_file() else sorted(p for p in s.rglob("*") if p.is_file())
    u = AuditUsage()
    for f in files:
        try:
            with logs.open_text(f) as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    try:
                        _audit_event(u, json.loads(line))
                    except (ValueError, KeyError, TypeError, AttributeError):
                        u.malformed += 1
        except (OSError, EOFError, ValueError):  # not text, or cut off
            u.malformed += 1
    return u


def _audit_event(u: AuditUsage, e: dict):
    for item in e.get("items", [e]):
        if item.get("stage") not in ("ResponseComplete", "ResponseStarted", "Panic"):
            continue
        u.events += 1
        when = item.get("requestReceivedTimestamp") or item.get("stageTimestamp") or ""
        if when:
            u.start, u.end = min(u.start, when), max(u.end, when)
        decision = (item.get("annotations") or {}).get("authorization.k8s.io/decision")
        if decision == "forbid" or (item.get("responseStatus") or {}).get("code") == 403:
            u.denied += 1
            if decision != "forbid" or item.get("impersonatedUser") or not (item.get("user") or {}).get("username"):
                continue  # refused by something other than RBAC, or it does not tell which of two users was refused
        who = item.get("impersonatedUser") or item["user"]
        ref = item.get("objectRef")
        if ref:
            res = ref.get("resource", "") + (f"/{ref['subresource']}" if ref.get("subresource") else "")
            name = ref.get("name", "") if ref.get("resource") in NAMED else ""
            a = Access(who["username"], frozenset(who.get("groups") or ()), item["verb"], ref.get("apiGroup", ""),
                       res, ref.get("namespace", ""), name)
        else:
            a = Access(who["username"], frozenset(who.get("groups") or ()), item["verb"], "", "", "", "",
                       item.get("requestURI", "").split("?")[0])
        if decision == "forbid":
            u.refused[a] = max(u.refused.get(a, ""), when)
            continue
        _note(u, a, when)
        if by := _allowed_by((item.get("annotations") or {}).get("authorization.k8s.io/reason") or ""):
            u.through.setdefault(by, set()).add(who["username"])
        if item.get("impersonatedUser"):
            for group, resource, space, name in _acting_as(who):
                _note(u, Access(item["user"]["username"], frozenset(item["user"].get("groups") or ()), "impersonate",
                                group, resource, space, name), when)


def _acting_as(who: dict):
    """(API group, resource, namespace, name) of each permission it takes to act as somebody else."""
    given = {"system:authenticated", "system:unauthenticated"}  # Kubernetes adds these by itself
    name = who["username"]
    if name.startswith("system:serviceaccount:") and name.count(":") == 3:
        space, account = name.split(":")[2:]
        given |= {"system:serviceaccounts", f"system:serviceaccounts:{space}"}
        yield "", "serviceaccounts", space, account
    else:
        yield "", "users", "", ""
    if set(who.get("groups") or ()) - given:
        yield "", "groups", "", ""
    if who.get("uid"):
        yield "authentication.k8s.io", "uids", "", ""
    for key in who.get("extra") or {}:
        yield "authentication.k8s.io", f"userextras/{key.lower()}", "", ""


_REASON = re.compile(r'RBAC: allowed by (ClusterRoleBinding|RoleBinding) "([^"]+)" of (ClusterRole|Role) "([^"]+)"')


def _allowed_by(reason: str) -> tuple | None:
    """(kind of role, its name, namespace of the binding or "", (kind of binding, its name))"""
    if not (m := _REASON.search(reason)):
        return None
    name, _, space = m[2].partition("/") if m[1] == "RoleBinding" else (m[2], "", "")
    return m[3], m[4], space, (m[1], name)


def _note(u, a, when):
    for who in (a.user, *a.groups):
        u.active.setdefault(who, set()).add(when[:10])
    u.seen[a] += 1
    u.first[a] = min(u.first.get(a, "9999"), when)
    u.last[a] = max(u.last.get(a, ""), when)


# ---- rules ---------------------------------------------------------------------
def rule_allows(rule: dict, a: Access) -> bool:
    verbs = rule.get("verbs") or []
    if "*" not in verbs and a.verb not in verbs:
        return False
    if a.url:
        return any(u == "*" or u == a.url or (u.endswith("*") and a.url.startswith(u[:-1]))
                   for u in rule.get("nonResourceURLs") or [])
    groups, resources = rule.get("apiGroups") or [], rule.get("resources") or []
    if "*" not in groups and a.group not in groups:
        return False
    sub = a.resource.partition("/")[2]
    if not ("*" in resources or a.resource in resources or (sub and f"*/{sub}" in resources)):
        return False
    names = rule.get("resourceNames") or []
    return not names or a.name in names or a.name == ""


OTHER = "\0"  # stands for whatever the audit policy does not name


class AuditPolicy:
    """Which requests the API server was told not to log. Where it logs only part of them, they count as hidden."""

    def __init__(self, path: Path | None):
        self.known = path is not None
        doc = (yaml.safe_load(textfile.read(path)) or {}) if path else {}
        self.rules = [{**r, "omitStages": [*(r.get("omitStages") or []), *(doc.get("omitStages") or [])]}
                      for r in doc.get("rules") or []]

    def hides(self, subjects, verb, group, resource, url="") -> bool:
        return self.known and any(self._hidden(s, verb, group, resource, url) for s in subjects)

    def _hidden(self, subject, verb, group, resource, url) -> bool:
        """The first rule that fits decides. One that fits only some of these requests leaves the rest to later rules."""
        for r in self.rules:
            sure = self._about(r, *subject)
            if sure is False or (r.get("verbs") and verb not in r["verbs"]):
                continue
            if url:
                if not any(_url_in(url, p) for p in r.get("nonResourceURLs") or []) and (
                        r.get("nonResourceURLs") or r.get("resources") or r.get("namespaces")):
                    continue
            elif r.get("resources"):
                fits = [x for x in r["resources"] if (x.get("group") or "") == group and (
                    not x.get("resources") or any(_audit_resource(resource, p) for p in x["resources"]))]
                if not fits:
                    continue
                sure = sure and any(not x.get("resourceNames") for x in fits)
            elif r.get("nonResourceURLs"):
                continue
            none = r.get("level") == "None" or "ResponseComplete" in r["omitStages"]
            if none or (sure and not r.get("namespaces")):
                return none
        return True  # no rule fits, and then nothing is logged

    @staticmethod
    def _about(rule, kind, name):
        """True, False, or None when it depends on who exactly is calling."""
        users, groups = rule.get("users") or [], set(rule.get("userGroups") or [])
        if kind == "User":
            if users and name not in users:
                return False
            mine = {"system:authenticated"}
            if name.startswith("system:serviceaccount:"):
                mine |= {"system:serviceaccounts", f"system:serviceaccounts:{name.split(':')[2]}"}
                return not groups or bool(mine & groups)
        else:
            if users:
                return None
            mine = {"system:authenticated", name}
        if not groups or mine & groups:
            return True
        # Which other groups a person is in is not known. The system's own groups are for the system.
        return None if name.startswith("system:") or any(not g.startswith("system:") for g in groups) else False

    def unseen(self, subjects, verb, group, resource, url) -> set:
        """The parts of one wildcard grant that the log may not show, as grants of their own."""
        if not self.known:
            return set()
        named = [x for r in self.rules for x in r.get("resources") or []]
        if url:
            verbs = URL_VERBS if verb == "*" else {verb}
            # (what to keep, an example of it)
            places = [("", "", u, u.replace("*", OTHER)) for u in
                      {url, *(u for r in self.rules for u in r.get("nonResourceURLs") or [] if _url_in(u, url))}]
        else:
            verbs = {*VERBS, *(v for r in self.rules for v in r.get("verbs") or [])} if verb == "*" else {verb}
            places = []
            for g in {"*", *((x.get("group") or "") for x in named)} if group == "*" else {group}:
                inside = {resource}
                for r in {r for x in named if (x.get("group") or "") == g for r in x.get("resources") or []}:
                    parent, _, sub = r.partition("/")
                    parts = [f"{parent}/{x}" for x in SUBRESOURCES.get(parent, ("status", "scale"))] \
                        if sub == "*" and parent != "*" else [r]
                    inside |= {x for x in parts if resource == "*" or (resource.startswith("*/") and x.endswith(resource[1:]))}
                places += [(g, r, "", r.replace("*", OTHER)) for r in inside if r != "*/*"]
        out = set()
        for g, r, u, example in places:
            dark = {v for v in verbs if self.hides(subjects, v, g.replace("*", OTHER), "" if u else example, example if u else "")}
            out |= {("*", g, r, u)} if verb == "*" and dark >= verbs else {(v, g, r, u) for v in dark}
        return {x for x in out if not any(x != y and _covers(y, x) for y in out)}


def _combos(rule) -> set:
    """{(verb, group, resource, url)}"""
    if rule.get("nonResourceURLs"):
        return {(v, "", "", u) for v in rule["verbs"] for u in rule["nonResourceURLs"]}
    return {(v, g, r, "") for v in rule.get("verbs") or [] for g in rule.get("apiGroups") or [] for r in rule.get("resources") or []}


def newer(old: list, new: list) -> set:
    """What `new` rules hold and `old` ones did not, in the words the decisions use."""
    had = {c for r in old for c in _combos(r)}
    fresh = {c for r in new for c in _combos(r) if not any(w == c or _covers(w, c) for w in had)}
    return {f"{v} {r or u}" + (f".{g}" if g else "") if "*" not in (v, g, r) and "*" not in u else "everything else under \"*\""
            for v, g, r, u in fresh}


def _covers(wide, narrow) -> bool:
    fits = lambda w, n: w in ("*", n)
    return fits(wide[0], narrow[0]) and fits(wide[1], narrow[1]) and (
        fits(wide[2], narrow[2]) or (wide[2].startswith("*/") and narrow[2].endswith(wide[2][1:]))) and (
        _url_in(narrow[3], wide[3]) if wide[3] else not narrow[3])


def _url_in(url: str, pattern: str) -> bool:
    return pattern in ("*", url) or (pattern.endswith("*") and url.startswith(pattern[:-1]))


def _audit_resource(resource: str, pattern: str) -> bool:
    parent, _, sub = resource.partition("/")
    return pattern in ("*", resource) or bool(sub and pattern in (f"{parent}/*", f"*/{sub}"))


class RbacRefiner:
    def __init__(self, cluster: Cluster, usage: AuditUsage, policy: AuditPolicy, settings: Settings):
        self.c, self.usage, self.policy, self.cfg = cluster, usage, policy, settings
        self.changes: list[Change] = []
        self.skipped: list[Skipped] = []

    def _uses(self, subjects, scope):
        """[(call, how often)]. A refused call counts 0 times: if the role allows it now, it was just given back."""
        for a, n in [*self.usage.seen.items(), *((a, 0) for a in self.usage.refused if a not in self.usage.seen)]:
            if scope is not None and a.namespace != scope:
                continue
            if any((k == "User" and a.user == name) or (k == "Group" and name in a.groups) for k, name in subjects):
                yield a, n

    def run(self):
        bound = defaultdict(list)
        for b, role, name, subjects, scope in self.c.grants():
            if name == "cluster-admin" and role is None:
                self._cluster_admin(b, subjects, scope)
            elif role is None:
                self.skipped.append(Skipped(b.title, f"it points at {name}, which is not in these files"))
            else:
                bound[role].append((b, subjects, scope))
        for role in self.c.of("Role", "ClusterRole"):
            self._role(role, bound.get(role, []))
        return self

    def _judge(self, rule, uses, subjects) -> tuple[list[Decision], set]:
        """Verdict for every (verb, group, resource) the rule spells out or was used through."""
        combos, kept, out = set(), set(), []
        hits = defaultdict(int)
        last = {}
        for a, n in uses:
            if rule_allows(rule, a):
                key = (a.verb, a.group, a.resource, a.url)
                hits[key] += n
                last[key] = max(last.get(key, ""), self.usage.last.get(a, ""))
        combos = _combos(rule)
        plain = {c for c in combos if "*" not in c[0] and "*" not in c[1] and "*" not in c[2] and "*" not in c[3]}
        for key in sorted(plain | set(hits)):
            verb, group, res, url = key
            label = f"{verb} {res or url}" + (f".{group}" if group else "")
            pair = {"list": "watch", "watch": "list"}.get(verb)
            if key in hits and not hits[key]:
                out.append(Decision(label, KEEP, "it was refused at some point in this log, so somebody needs it"))
            elif key in hits:
                out.append(Decision(label, USED, "seen in the audit log", hits[key], last[key]))
            elif pair and (pair, group, res, url) in hits:
                out.append(Decision(label, KEEP, f"clients need it together with {pair}"))
            elif verb in INNER:
                out.append(Decision(label, BLIND, "Kubernetes checks it inside another request, which is all the log shows"))
            elif (group, res) in UNAUDITED:
                out.append(Decision(label, BLIND, "Kubernetes cannot audit it"))
            elif self.policy.hides(subjects, verb, group, res, url):
                out.append(Decision(label, BLIND, "the audit policy does not record it, or not everywhere"))
            else:
                out.append(Decision(label, UNUSED, "the audit log would show it, and it never appears"))
                continue
            kept.add(key)
        for key in list(hits):  # list and watch travel together, also when a wildcard granted them
            pair = {"list": "watch", "watch": "list"}.get(key[0])
            if pair and (pair, *key[1:]) not in kept and ("*" in rule["verbs"] or pair in rule["verbs"]):
                kept.add((pair, *key[1:]))
        wild = combos - plain
        for combo in sorted(wild):
            for part in sorted(self.policy.unseen(subjects, *combo) - kept):
                v, group, res, url = part
                kept.add(part)
                out.append(Decision(f"{v} {res or url}" + (f".{group}" if group else ""), BLIND,
                                    "the audit policy does not record it, or not everywhere"))
        wide = {k for k in kept if any("*" in part for part in k)}
        kept = {k for k in kept if not any(w != k and _covers(w, k) for w in wide)}  # one wide grant says it all
        if wild - kept:
            if "*" in (rule.get("resources") or []) and _inside("", rule.get("apiGroups")) and \
                    not any(r == "*" and g in ("", "*") for _, g, r, _ in kept):
                out.append(Decision("get nodes/proxy", ASSUMED, "Kubernetes cannot audit it, and only a wildcard "
                                                                "grants it"))
            out.append(Decision("everything else under \"*\"", UNUSED, "granted by a wildcard and never used"))
        return out, kept

    def _rules(self, rule, kept, uses, subjects) -> list[dict]:
        if rule.get("nonResourceURLs"):
            by_verbs = defaultdict(set)
            for v, _, _, u in kept:
                by_verbs[u].add(v)
            merged = defaultdict(list)
            for u, vs in sorted(by_verbs.items()):
                merged[tuple(sorted(vs))].append(u)
            return [{"nonResourceURLs": us, "verbs": list(vs)} for vs, us in merged.items()]
        whole = {(v, g, r, "") for v in rule["verbs"] for g in rule["apiGroups"] for r in rule["resources"]}
        if kept == whole:
            return [rule]
        by_res = defaultdict(set)
        for v, g, r, _ in kept:
            by_res[(g, r)].add(v)
        by_res = {k: {"*"} if "*" in vs else vs for k, vs in by_res.items()}
        out, merged = [], defaultdict(list)
        for (g, r), vs in sorted(by_res.items()):
            names = rule.get("resourceNames")
            if not names and self.cfg.narrow_resources and r == "secrets" and \
                    vs <= {"get", "update", "patch", "delete"} and \
                    not any(self.policy.hides(subjects, v, g, r) for v in vs):
                seen = {a.name for a, _ in uses if a.resource == r and a.group == g and rule_allows(rule, a)}
                names = sorted(seen) if seen and "" not in seen and len(seen) <= self.cfg.max_resources else None
            if names:
                out.append({"apiGroups": [g], "resources": [r], "resourceNames": list(names), "verbs": sorted(vs)})
            else:
                merged[(g, tuple(sorted(vs)))].append(r)
        out += [{"apiGroups": [g], "resources": rs, "verbs": list(vs)} for (g, vs), rs in merged.items()]
        return out

    def _role(self, role: Obj, grants):
        if role.file not in self.c.texts:
            return  # a chart makes it, and it was judged before, see by_hand
        if role.name.startswith("system:") or "aggregationRule" in role.raw:
            self.skipped.append(Skipped(role.title, "Kubernetes manages or assembles this role itself"))
            return
        if not grants:
            self.skipped.append(Skipped(role.title, "nothing in these files is bound to it"))
            return
        subjects = [s for _, subs, _ in grants for s in subs]
        users = [n for k, n in subjects if k == "User"]
        uses = list({a: (a, n) for _, subs, scope in grants for a, n in self._uses(subs, scope)}.values())
        if self._keep(role.title, users):
            return
        if not any(n for _, n in uses):
            self.skipped.append(Skipped(role.title, f"{', '.join(n for _, n in subjects)} made no recorded call. "
                                                    "Confirm it is not needed, then remove it by hand",
                                        "unused-principal"))
            return
        before = role.raw.get("rules") or []
        after, decisions, texts = [], [], []
        text = self.c.texts[role.file]
        rules_node = next(v for k, v in role.node.value if k.value == "rules")
        for rule, node in zip(before, rules_node.value):
            line = text.rfind("\n", 0, node.start_mark.index) + 1
            above = text[text.rfind("\n", 0, max(0, line - 1)) + 1:line].strip()
            if above.startswith("#") and marks.active(above, self.cfg.now()):
                indent = " " * (node.start_mark.column - 2)
                after.append(rule)
                texts.append(f"{indent}{above}\n{indent}- {text[node.start_mark.index:_leaf_end(node)]}")
                continue
            d, kept = self._judge(rule, uses, subjects)
            decisions += d
            new = self._rules(rule, kept, uses, subjects) if kept else []
            after += new
            indent = " " * (node.start_mark.column - 2)
            if new == [rule]:
                texts.append(indent + "- " + text[node.start_mark.index:_leaf_end(node)])
            else:
                texts += [_dump_rule(r, indent) for r in new]
        if after == before:
            self.skipped.append(Skipped(role.title, "nothing in it can be shown to be unused", "nothing-to-do"))
            return
        change = Change(role.title, role.file, role.line, sorted({n for _, n in subjects}), before, after, [],
                        decisions, 0, kind="rbac", cloud="kubernetes", source=role)
        if rules_node.flow_style:
            change.blocked = "its rules are written in one-line style; reformat them first"
        else:
            line = text.rfind("\n", 0, rules_node.start_mark.index) + 1
            body = "\n".join(texts)
            if not texts:  # an empty list must sit on the same line as its key
                line = next(k for k, _ in role.node.value if k.value == "rules").end_mark.index
                body = ": []"
            change.edits = [Edit(role.file, line, _leaf_end(rules_node), body)]
        if role.kind == "ClusterRole" and all(scope is None for _, _, scope in grants):
            spaces = {a.namespace for a, _ in uses if a.resource}
            if len(spaces) == 1 and "" not in spaces:
                change.notes.append(f"Every call was in namespace {spaces.pop()}. A Role and RoleBinding there would "
                                    "be tighter still than this cluster-wide one.")
        self._hands_out(change, uses)
        self._finish(change)

    def _keep(self, title, users) -> bool:
        names = {u.rsplit(":", 1)[-1] for u in users} | set(users)
        if names & set(self.cfg.keep_principals):
            self.skipped.append(Skipped(title, "its identity is on your keep list"))
            return True
        return False

    def _cluster_admin(self, b: Obj, subjects, scope):
        uses = list(self._uses(subjects, scope))
        users = [n for k, n in subjects if k == "User"]
        if self._keep(b.title, users):
            return
        if not any(n for _, n in uses):
            self.skipped.append(Skipped(b.title, "bound to cluster-admin and made no recorded call. Confirm it is not "
                                                 "an emergency identity, then remove it by hand", "unused-principal"))
            return
        decisions, after = [], []
        for rule in CLUSTER_ADMIN:
            d, kept = self._judge(rule, uses, subjects)
            decisions += d
            after += self._rules(rule, kept, uses, subjects) if kept else []
        name = f"{b.name}-least-privilege"
        fields = {k.value: v for k, v in b.node.value}
        meta = {k.value: v for k, v in fields["metadata"].value}
        ref = {k.value: v for k, v in fields["roleRef"].value}
        end = _leaf_end(b.node)
        pad = " " * b.node.start_mark.column
        role = f"\n{pad[2:] + '- ' if b.listed else '---' + chr(10)}apiVersion: rbac.authorization.k8s.io/v1\n" \
               f"{pad}kind: ClusterRole\n{pad}metadata:\n{pad}  name: {name}\n{pad}rules:\n" + \
               "\n".join(_dump_rule(r, pad + "  ") for r in after)
        change = Change(b.title, b.file, b.line, sorted({n for _, n in subjects}), CLUSTER_ADMIN, after, [
            Edit(b.file, meta["name"].start_mark.index, meta["name"].end_mark.index, name),
            Edit(b.file, ref["name"].start_mark.index, ref["name"].end_mark.index, name),
            Edit(b.file, end, end, role)], decisions, 0, kind="rbac", cloud="kubernetes", source=b)
        if b.node.flow_style:
            change.blocked = "it is written in one-line style; reformat it first"
        change.review.append(f"Kubernetes cannot repoint a binding, so this creates {name}. The old {b.kind} "
                             f"{b.name} must be deleted (kubectl delete, or pruning in your GitOps tool) or nothing "
                             "is gained")
        self._hands_out(change, uses)
        self._finish(change)

    @staticmethod
    def _hands_out(change, uses):
        if any(a.group == "rbac.authorization.k8s.io" and a.verb in ("create", "update", "patch") for a, _ in uses):
            change.review.append("it creates or changes roles or bindings, and Kubernetes lets it hand out only what it "
                                 "holds itself. Check that it still holds everything it hands out")

    def _finish(self, change):
        if self.usage.days < self.cfg.min_days:
            change.review.append(waits.later(f"the audit log covers {self.usage.days:.0f} days, less than the "
                                             f"{self.cfg.min_days:.0f} you asked for",
                                             waits.after(self.usage.start, self.cfg.min_days)))
        if change.count(ASSUMED):
            change.review.append("access to every kubelet (nodes/proxy) is dropped. Kubernetes cannot audit its use, "
                                 "so confirm the workload does not need it")
        if not self.policy.known:
            change.review.append(waits.give("no audit policy file was given, so it is assumed that every request is logged",
                                            "the audit policy file (--audit-policy)"))
        if self.usage.malformed:
            change.review.append(f"{self.usage.malformed} audit entries could not be read")
        self.changes.append(change)


def _inside(value, allowed) -> bool:
    return value in (allowed or []) or "*" in (allowed or [])


def _leaf_end(node) -> int:
    """End of the last real token. PyYAML's own mark runs on into following comments."""
    if isinstance(node, yaml.ScalarNode) or node.flow_style or not node.value:
        return node.end_mark.index
    last = node.value[-1]
    return _leaf_end(last[1] if isinstance(last, tuple) else last)


def _dump_rule(rule: dict, indent: str) -> str:
    lines = [f"{k}: {json.dumps(v)}" for k, v in rule.items()]
    return "\n".join(f"{indent}{'- ' if i == 0 else '  '}{line}" for i, line in enumerate(lines))


# ---- giving back -----------------------------------------------------------------
def give_back(cluster: Cluster, usage: AuditUsage, removed: list) -> tuple[list[Change], list[Skipped]]:
    """`removed`: [(role title, title once the change is in, rules before, identities, end of that log)]."""
    changes, skipped, roles = [], [], {o.title: o for o in cluster.of("Role", "ClusterRole")}
    bound = defaultdict(list)  # role title -> [(kind and name of who holds it, namespace or None)]
    allowed = []  # everything these files allow today
    for _, role, _, subjects, scope in cluster.grants():
        if role:
            bound[role.title] += [(s, scope) for s in subjects]
            allowed.append((subjects, scope, role.raw.get("rules") or []))

    def reaches(a, held):
        return any((scope is None or a.namespace == scope) and
                   ((kind == "User" and a.user == name) or (kind == "Group" and name in a.groups))
                   for (kind, name), scope in held)
    groups = defaultdict(list)
    for item in removed:
        groups[item[1]].append(item)
    for title, runs in sorted(groups.items()):
        wanted = {}
        for a, when in sorted(usage.refused.items(), key=lambda x: (x[0].verb, x[0].resource, x[0].url, x[0].name)):
            rule = next((r for _, _, rules, who, until in runs if when > until and (a.user in who or a.groups & set(who))
                         for r in rules if rule_allows(r, a)), None)
            if rule and not any(reaches(a, [(s, scope) for s in subjects]) and any(rule_allows(r, a) for r in rules)
                                for subjects, scope, rules in allowed):
                wanted[a] = (rule, when)
        role = roles.get(title)
        if role:
            wanted = {a: x for a, x in wanted.items() if reaches(a, bound[title])}
        if not wanted:
            continue
        decisions = [Decision(f"{a.verb} {a.resource or a.url}" + (f".{a.group}" if a.group else "")
                              + (f" named {a.name}" if a.name else "") + (f" in {a.namespace}" if a.namespace else ""),
                              RESTORED, "refused after the change", 1, when) for a, (_, when) in wanted.items()]
        node = role and next((v for k, v in role.node.value if k.value == "rules"), None)
        if node is None or node.flow_style or not node.value:
            why = "it is not in these files any more" if role is None else "its rules are not written as a list of lines"
            skipped.append(Skipped(title, f"{', '.join(d.action for d in decisions)} is refused now, but {why}. Add it by "
                                          "hand", cloud="kubernetes"))
            continue
        new = []
        for a, (rule, _) in wanted.items():
            if a.url:
                made = {"nonResourceURLs": [a.url], "verbs": [a.verb]}
            else:
                made = {"apiGroups": [a.group], "resources": [a.resource], "verbs": [a.verb]}
                # create, list and watch do not name one object; a name would make the rule useless
                names = [a.name] if a.name and a.verb not in ("create", "list", "watch", "deletecollection") else \
                    rule.get("resourceNames")
                if names:
                    made["resourceNames"] = list(names)
            if made not in new:
                new.append(made)
        end = _leaf_end(node)
        indent = " " * (node.value[0].start_mark.column - 2)
        before = role.raw.get("rules") or []
        when = max(when for _, when in wanted.values())
        c = Change(role.title, role.file, role.line, sorted({a.user for a in wanted}), before, before + new,
                   [Edit(role.file, end, end, "".join(
                       f"\n{indent}# {marks.given_back(when)}\n{_dump_rule(r, indent)}" for r in new))], decisions, 0,
                   kind="rbac", cloud="kubernetes", source=role,
                   review=["make sure this was your own job. A stolen key trying doors looks the same in the logs"])
        c.added, c.within = [], [rules for _, _, rules, _, _ in runs]
        c.refused = list(wanted)
        changes.append(c)
    return changes, skipped
