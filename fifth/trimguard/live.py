"""Compare the code with what an account itself says it holds: work done by hand, and holders this code does not know.

The files are what each cloud's own command prints:
  AWS           aws iam get-account-authorization-details
  Google Cloud  gcloud projects get-iam-policy PROJECT --format=json
  Azure         az role assignment list --all
  Kubernetes    kubectl get clusterroles,roles,clusterrolebindings,rolebindings -A -o json
"""
from __future__ import annotations

import json
import urllib.parse
from collections import defaultdict

from . import catalog
from .iam import parse_policy
from .prove import never_wider, rbac_never_wider

HANDED = "hands this policy to other code"  # a doubt from doubt.py that the live account settles
INLINE = {"aws_iam_role_policy": "role", "aws_iam_user_policy": "user", "aws_iam_group_policy": "group"}


def knows(doc) -> str:
    """Which cloud a file is from, or nothing."""
    if isinstance(doc, dict) and isinstance(doc.get("RoleDetailList"), list):
        return "aws"
    if isinstance(doc, dict) and isinstance(doc.get("bindings"), list):
        return "gcp"
    if isinstance(doc, list) and any(isinstance(x, dict) and "roleDefinitionId" in x and "principalId" in x for x in doc):
        return "azure"
    if isinstance(doc, dict) and str(doc.get("kind")).endswith("List") and any(
            str(x.get("kind")).endswith("Binding") for x in doc.get("items") or [] if isinstance(x, dict)):
        return "kubernetes"
    return ""


def compare(files: list, project, cluster, changes) -> list[str]:
    """Adds to the changes what a person has to know first. Returns notes."""
    notes = []
    for path, doc in files:
        cloud = knows(doc)
        mine = [c for c in changes if c.cloud == cloud and c.decisions]
        try:
            notes += {"aws": _aws, "gcp": _gcp, "azure": _azure, "kubernetes": _kubernetes}[cloud](
                doc, cluster if cloud == "kubernetes" else project, mine, path.name)
        except (KeyError, TypeError, AttributeError) as err:
            raise ValueError(f"{path} is cut off or not what the command prints ({err!r})") from None
    return notes


# ---- AWS -----------------------------------------------------------------------
class Account:
    def __init__(self, doc: dict):
        self.holders, self.policies, self.attached = {}, {}, defaultdict(set)
        for key, word in (("RoleDetailList", "Role"), ("UserDetailList", "User"), ("GroupDetailList", "Group")):
            for h in doc.get(key) or []:
                inline = {p["PolicyName"]: _document(p["PolicyDocument"])
                          for p in h.get(f"{word}PolicyList") or []}
                managed = {p["PolicyArn"] for p in h.get("AttachedManagedPolicies") or []}
                self.holders[h["Arn"]] = {"name": h[f"{word}Name"], "inline": inline, "managed": managed,
                                          "boundary": (h.get("PermissionsBoundary") or {}).get("PermissionsBoundaryArn", "")}
                for arn in managed:
                    self.attached[arn].add(h[f"{word}Name"])
        for p in doc.get("Policies") or []:
            now = next((v for v in p.get("PolicyVersionList") or [] if v.get("IsDefaultVersion")), None)
            if now and now.get("Document"):
                self.policies[p["Arn"]] = _document(now["Document"])


def _document(value):
    """The command prints an object, the API itself an encoded string."""
    return parse_policy(json.loads(urllib.parse.unquote(value)) if isinstance(value, str) else value)


def _aws(doc, project, changes, file) -> list[str]:
    live = Account(doc)
    accounts = {a.split(":")[4] for a in live.holders}
    ours = {p.split(":")[4] for p in project.principals if p.count(":") >= 5} if project else set()
    if not accounts & ours:
        return [f"{file} is about account {', '.join(sorted(accounts)) or 'nobody'}, which this code does not make anything in. It was "
                "left aside"]
    for c in changes:
        c.review += _drift(c, project, live)
        if not any(a in live.policies for a, d in project.policy_docs.items() if d is c.source):
            continue
        known = {project.principals[p].name for p in c.principals if p in project.principals}
        c.review = [r for r in c.review if HANDED not in r]
        others = sorted(set().union(*(live.attached[a] for a, d in project.policy_docs.items() if d is c.source)) - known)
        if others:
            c.review.append(f"in the live account {', '.join(others[:5])}{' and others' if len(others) > 5 else ''} "
                            f"{'holds' if len(others) == 1 else 'hold'} this policy too, and would lose the same permissions")
    for c in changes:
        for p in c.principals:
            now, there = live.holders.get(p), project.principals.get(p)
            if now and there and now["boundary"]:
                c.unread = [u if u != f"the permissions boundary of {there.name}, which is not in this code" else
                            f"the permissions boundary of {there.name}, {now['boundary']}, which is not in this code" for u in c.unread]
    return [f"The code was compared with the live account in {file}. The file does not say when it was made"]


def _drift(c, project, live) -> list[str]:
    """Each place the changed policy is written to, against what the account holds there now."""
    out = []
    if c.kind in ("replace-managed", "delete") and hasattr(c.source, "policy_arn"):
        for p in c.principals:
            if p in live.holders and c.source.policy_arn not in live.holders[p]["managed"]:
                out.append(f"in the live account {live.holders[p]['name']} does not hold {c.source.policy_arn.rsplit('/', 1)[-1]}")
        return out
    for address, kind in getattr(c.source, "owners", {}).items():
        row = next((r for r in project.resources if r["address"] == address), None)
        if row is None:
            continue
        name = str(row["values"].get("name"))
        if kind in INLINE:
            who = str(row["values"].get(INLINE[kind])).rsplit("/", 1)[-1]
            holder = next((h for h in live.holders.values() if h["name"] == who), None)
            if holder is None:
                continue  # the code has not been applied yet
            now = holder["inline"].get(name)
            where = f"the policy {name} of {who}"
        elif kind == "aws_iam_policy":
            now = next((live.policies[a] for a, d in project.policy_docs.items() if d is c.source and a in live.policies
                        and a.rsplit("/", 1)[-1] == name), None)
            where = f"the policy {name}"
            if now is None:
                continue
        else:
            continue
        if now is None:
            out.append(f"the live account does not have {where}")
        elif why := _differs([list(b) for b, _ in c.pairs], now, never_wider, lambda x: catalog.canonical(x["action"]) or x["action"]):
            out.append(f"{where} is not the same in the live account: {why}. Terraform would overwrite that")
    return list(dict.fromkeys(out))


def _differs(forms: list, now: list, wider, show) -> str:
    """Nothing when one of the forms means the same as what is live."""
    said = ""
    for form in forms:
        more, less = wider(form, now), wider(now, form)
        if more["proved"] and less["proved"]:
            return ""
        x = more["counterexample"] or less["counterexample"]
        said = said or (("it allows more, such as " if not more["proved"] else "it allows less, for example not ") + show(x) if x else
                        "it could not be shown to mean the same")
    return said


# ---- Google Cloud ----------------------------------------------------------------
def _gcp(doc, project, changes, file) -> list[str]:
    from .gcp import _lower
    held = defaultdict(set)
    for b in doc["bindings"]:
        for m in b.get("members") or []:
            held[b["role"]].add(_lower(m))
    for c in changes:
        if c.kind == "role":
            ident = str(c.source.row["values"].get("role_id"))
            now = set().union(*(who for role, who in held.items() if role.endswith(f"/roles/{ident}")))
            if others := sorted(now - set(c.principals)):
                c.review.append(f"in the live project {', '.join(others[:5])} {'holds' if len(others) == 1 else 'hold'} this role too, "
                                "and would lose the same permissions")
        elif c.source.rows[0]["type"].startswith("google_project_iam") and c.source.role.startswith("roles/"):
            for who in c.principals:
                if who not in held.get(c.source.role, ()):
                    c.review.append(f"the live project does not give {c.source.role} to {who.split(':', 1)[-1]}")
    return [f"The code was compared with the project's own policy in {file}. It holds the grants on the project itself, not those on "
            "single resources, folders or the organisation"]


# ---- Azure -----------------------------------------------------------------------
def _azure(doc, project, changes, file) -> list[str]:
    live = defaultdict(int)
    for x in doc:
        live[str(x.get("roleDefinitionName")).lower()] += 1
    for c in changes:
        if c.kind != "role":
            continue
        name = str(c.source.row["values"].get("name")).lower()
        here = sum(name == str(r["values"].get("role_definition_name")).lower() or c.source.key == str(
            r["values"].get("role_definition_id")).split("|")[0].lower() for r in project.resources
            if r["type"] == "azurerm_role_assignment")
        if live[name] > max(here, len(c.principals)):
            c.review.append(f"the live subscription gives this role {live[name]} times, and this code only "
                            f"{max(here, len(c.principals))}. The others would lose the same permissions")
    return [f"The code was compared with the role assignments in {file}. Azure names holders by an id, so only the number of "
            "assignments of a role can be compared"]


# ---- Kubernetes ------------------------------------------------------------------
def _kubernetes(doc, cluster, changes, file) -> list[str]:
    title = lambda x: "/".join(filter(None, (x["kind"], x["metadata"].get("namespace"), x["metadata"]["name"])))
    items = {title(x): x for x in doc["items"]}
    ours = {o.title for o in cluster.objects}
    for c in changes:
        role = c.source
        if role.kind not in ("Role", "ClusterRole"):
            continue
        now = items.get(role.title)
        if now is None:
            c.review.append(f"the live cluster does not have {role.title}")
            continue
        if why := _differs([role.raw.get("rules") or []], now.get("rules") or [], rbac_never_wider, _rule):
            c.review.append(f"{role.title} is not the same in the live cluster: {why}. Applying these files would overwrite that")
        others = sorted(t for t, x in items.items() if x["kind"].endswith("Binding") and t not in ours and _uses(x, role))
        if others:
            c.review.append(f"in the live cluster {', '.join(others[:5])} {'uses' if len(others) == 1 else 'use'} this role too, and "
                            "whoever stands behind it would lose the same permissions")
    return [f"The files were compared with the live cluster in {file}"]


def _uses(binding: dict, role) -> bool:
    ref = binding["roleRef"]
    return (ref["kind"], ref["name"]) == (role.kind, role.name) and (
        role.kind == "ClusterRole" or binding["metadata"]["namespace"] == role.namespace)


def _rule(x) -> str:
    return " ".join(str(v) for v in x.values() if v) if isinstance(x, dict) else str(x)
