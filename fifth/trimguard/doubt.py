"""What the evidence cannot carry. Each doubt sends a change to a person.

The refiners judge every permission. This looks at what stands behind them: was the identity itself seen often enough, does a job
of it still have to come round, does somebody outside this code hold the same permissions, and which parts could not be read?
"""
from __future__ import annotations

import re
from collections import defaultdict

from . import k8s, live, schedules, waits, workloads
from .tfmodel import is_unknown, plain

HOPS = 3  # from a timetable over what it starts to the role that uses: rule, target, function, role
ACCOUNT_LINKS = ("eks.amazonaws.com/role-arn", "iam.gke.io/gcp-service-account")  # what a Kubernetes account acts as in a cloud


def weigh(project, cluster, changes, usages: dict, policy_known: bool, cfg) -> list[str]:
    """`usages` holds the logs of each cloud. Returns notes about what no single change can say."""
    live = [c for c in changes if c.decisions]
    runs = workloads.find(project, cluster, _value, _strings)
    for c in live:
        u = usages[c.cloud]
        c.scope = {"from": u.start[:10], "to": u.end[:10], "days": round(u.days),
                   "active": {_name(who): len(u.active.get(who) or ()) for who in c.principals},
                   "runs": sorted({x for who in c.principals for x in runs.get(who, ())})}
        c.review += _seldom_seen(c, usages[c.cloud], cfg)
        if c.cloud == "aws":
            c.review += _exported(c, project)
            c.unread += _boundary(c, project) + (unread(c.source) if c.kind == "edit" else [])
            if not policy_known and usages["aws"].recorded:
                c.review.append(waits.give("nobody gave the trail's settings, so it is only assumed that it records every management "
                                           "call. Add them with --trail", "the trail's settings (--trail)"))
        if c.cloud == "kubernetes":
            c.review += _bound_elsewhere(c, cluster, usages[c.cloud])
    return _timetables(project, cluster, live, usages)


def _name(who: str) -> str:
    return who.split(":", 5)[-1].rsplit("/", 1)[-1] if who.startswith("arn:") else who


def _seldom_seen(c, usage, cfg) -> list[str]:
    """Ninety days of logs say little about somebody who was there on one of them."""
    if usage.days < cfg.min_days:
        return []  # said already
    out, never = [], []
    for who in c.principals:
        days = usage.active.get(who) or set()
        name = _name(who)
        if not days:
            never.append(name)
            continue
        first, last = min(days), max(days)
        span = usage.since(first + "T00:00:00Z") - usage.since(last + "T00:00:00Z")
        if len(days) < cfg.min_active_days:
            out.append(f"{name} was at work on {len(days)} day{'s' * (len(days) > 1)} only ({', '.join(sorted(days))}), which says "
                       "little about what else it needs")
        elif span < cfg.min_days / 2:
            text = f"{name} was only seen from {first} to {last}, which says little about what else it needs"
            still = usage.since(last + "T00:00:00Z") <= span  # it may have stopped for good, and then no day will come
            out.append(waits.later(text, waits.after(first + "T00:00:00Z", cfg.min_days / 2)) if still else text)
    if never:
        out.append(f"{', '.join(never[:5])}{f' and {len(never) - 5} more' if len(never) > 5 else ''} "
                   f"hold{'s' * (len(never) == 1)} the same permissions and made no call the logs show, so what "
                   f"{'it needs' if len(never) == 1 else 'they need'} is not known")
    return out


# ---- somebody outside this code ------------------------------------------------
def _exported(c, project) -> list[str]:
    """A policy whose ARN leaves the code can be attached where this tool does not look."""
    mine = {arn for arn, doc in project.policy_docs.items() if doc is c.source}
    if not mine:
        return []
    names = {(r["type"], r["name"]) for r in project.resources if r["type"] == "aws_iam_policy" and r["values"].get("arn") in mine}
    out = []
    for m in project.modules:
        if m.parent:
            continue
        for name, block in m.outputs.items():
            if "value" not in block.attrs:
                continue
            text = project.texts[block.file][block.start:block.end]
            if any(re.search(rf"\b{t}\.{re.escape(n)}\b", text) for t, n in names) or \
                    mine & set(_strings(m.output(name))):
                out.append(waits.give(f"the output \"{name}\" {live.HANDED}. Whoever attaches it there loses the same "
                                      "permissions", "an export of the live account (--evidence)"))
    return list(dict.fromkeys(out))


def _strings(value):
    if isinstance(value, str):
        yield value
    for v in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from _strings(v)


def _boundary(c, project) -> list[str]:
    out = []
    for arn in c.principals:
        p = project.principals[arn]
        value = project.resource(p.address)["values"].get("permissions_boundary") if p.kind != "group" else None
        if value and p.boundary is None:
            out.append(f"the permissions boundary of {p.name}, which is not in this code")
    return out


def _bound_elsewhere(c, cluster, audit) -> list[str]:
    """The API server writes down which binding let a request through. Some may not be in these files."""
    role = c.source if c.source.kind in ("Role", "ClusterRole") else None
    if role is None:
        return []  # a binding to cluster-admin gets a role of its own
    known = {(b.kind, b.name, b.namespace) for b, r, _, _, _ in cluster.grants() if r is role}
    who = {user for (kind, name, space, b), users in audit.through.items()
           if (kind, name) == (role.kind, role.name) and (role.kind == "ClusterRole" or space == role.namespace)
           and (*b, space) not in known for user in users}
    if not who and not audit.through:  # an older or special API server that does not say
        gone = [r for r in c.before if r not in c.after]
        ours = [(subs, scope, r) for _, r, _, subs, scope in cluster.grants() if r]
        who = {a.user for a in audit.seen if a.user.startswith("system:serviceaccount:") and ":kube-system:" not in a.user
               and (role.kind == "ClusterRole" or a.namespace == role.namespace) and a.user not in c.principals
               and any(k8s.rule_allows(r, a) for r in gone) and not any(k8s.rule_allows(r, a) for r in c.after)
               and not any(("User", a.user) in subs and scope in (None, a.namespace) and
                           any(k8s.rule_allows(x, a) for x in r.raw.get("rules") or []) for subs, scope, r in ours)}
        verb = "may get its access from this role through a binding that is not in these files"
    else:
        verb = "gets its access from this role through a binding that is not in these files"
    return [f"{user} {verb}" for user in sorted(who)[:5]]


# ---- jobs that still have to come round ----------------------------------------
def _timetables(project, cluster, changes, usages) -> list[str]:
    notes, late = [], defaultdict(list)  # identity -> what to say
    span = lambda cloud: (usages[cloud].start, usages[cloud].end) if cloud in usages else ("9999", "")
    days = lambda cloud, who: usages[cloud].active.get(who) or () if cloud in usages else ()
    for o in cluster.of("CronJob") if cluster else ():
        spec = o.raw.get("spec") or {}
        account = k8s.pod_spec(o).get("serviceAccountName") or "default"
        holder = next((s for s in cluster.of("ServiceAccount") if (s.namespace, s.name) == (o.namespace, account)), None)
        links = (holder.raw["metadata"].get("annotations") or {}) if holder else {}
        outside = [("" if ":" in links[k] else "serviceAccount:") + links[k] for k in ACCOUNT_LINKS if k in links]
        for who, clouds in [(f"system:serviceaccount:{o.namespace}:{account}", ("kubernetes",)),
                            *((x, ("aws", "gcp")) for x in outside)]:
            for cloud in clouds:
                if why := schedules.missed(spec.get("schedule", ""), *span(cloud), days(cloud, who)):
                    late[cloud, who].append(waits.like(f"{o.title} works as {who.rsplit(':', 1)[-1]}: {why}", why))
    links = None
    for r in project.resources if project else ():
        cloud = "aws" if r["type"].startswith("aws_") else "gcp" if r["type"].startswith("google_") else "azure"
        for text in dict.fromkeys(_plans(r["values"])):
            links = links or _Links(project)
            who, sure = _workers(links, r)
            for w in who:
                if why := schedules.missed(text, *span(cloud), days(cloud, w)):
                    late[cloud, w].append(waits.like(f"{plain(r['address'])}: {why}", why))
            if not (why := schedules.missed(text, *span(cloud))):
                continue
            said = f"{plain(r['address'])}: {why}"
            if not who and not sure:
                notes.append(f"{plain(r['address'])}: {why}. Which identity it works as could not be worked out, so every "
                             "change was marked for your judgement")
                for c in changes:
                    if c.cloud == cloud:
                        c.review.append(waits.like(f"a job of this code still has to run, and it may work as this identity. {said}", why))
    for c in changes:
        c.review += dict.fromkeys(x for who in c.principals for x in late.get((c.cloud, who), ()))
    return list(dict.fromkeys(notes))


def _plans(values, key="") -> list[str]:
    """Every timetable in the settings of a resource, whatever the provider calls the field."""
    if isinstance(values, dict):
        return [x for k, v in values.items() for x in _plans(v, k if isinstance(v, (str, list)) else key)]
    if isinstance(values, list):
        return [x for v in values for x in _plans(v, key)]
    ours = isinstance(values, str) and not is_unknown(values) and re.search("schedule|cron", key)
    return [values] if ours and schedules.runs_on(values) not in (None, "often") else []


class _Links:
    """Which resource names which, in the words of the code."""
    def __init__(self, project):
        self.here, self.named, self.lost, self.by = defaultdict(list), {}, set(), defaultdict(list)
        self.accounts = {str(_value(r, k)): w for r in project.resources for w in [_identity(r)] if w
                         for k in ("arn", "email", "id", "principal_id")}
        for r in project.resources:
            text = project.texts[r["file"]][r["block"].start:r["block"].end]
            self.named[r["address"]] = {m[1] for m in _NAME.finditer(text)}
            if re.search(r"\b(module|data|var)\.", text):
                self.lost.add(r["address"])
            self.here[id(r["module"]), f"{r['type']}.{r['name']}"].append(r)
            for name in self.named[r["address"]]:
                self.by[id(r["module"]), name].append(r)


_NAME = re.compile(r"\b([a-z]\w*\.[A-Za-z_][\w-]*)")


def _workers(links: _Links, start) -> tuple[set, bool]:
    """The identities a job may work as: named by what it starts, up to a few steps away. False when a trace gets lost."""
    home, me = id(start["module"]), f"{start['type']}.{start['name']}"
    found, sure, seen = set(), True, set()
    todo = [start, *(r for r in links.by[home, me] if r is not start)]
    for _ in range(HOPS):
        following = []
        for r in todo:
            if r["address"] in seen:
                continue
            seen.add(r["address"])
            if who := _identity(r):
                found.add(who)
                continue
            hits = {links.accounts[s] for s in _strings(r["values"]) if s in links.accounts}
            found |= hits
            sure &= bool(hits) or r["address"] not in links.lost
            following += [x for name in sorted(links.named[r["address"]]) for x in links.here.get((home, name), ())
                          if x["address"] not in seen and x["type"] != "aws_iam_policy"]
        todo = following
    return found, sure


def _value(r, name: str):
    """A setting of a resource, or what the cloud will make of it."""
    return r["values"].get(name) or r["module"]._computed(r["type"], r["address"], name, r["block"], r["scope"])


def _identity(r) -> str | None:
    if r["type"] in ("aws_iam_role", "aws_iam_user"):
        return _value(r, "arn")
    if r["type"] == "google_service_account":
        return f"serviceAccount:{_value(r, 'email')}"
    if r["type"] == "azurerm_user_assigned_identity":
        return _value(r, "principal_id")
    return None


def unread(document) -> list[str]:
    """Statements of a policy whose content could not be worked out. They stay as they are."""
    return [f"statement {s.index + 1} of {document.name}: {s.hold}" for s in document.statements
            if any(is_unknown(a) for v in s.values for a in (*v.actions, *v.not_actions))]
