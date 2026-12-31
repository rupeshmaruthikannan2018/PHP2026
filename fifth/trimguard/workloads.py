"""What runs as an identity: the programs that stop when a change is wrong. Read from the code, so it knows only what is in there."""
from __future__ import annotations

from . import k8s
from .tfmodel import plain

IDENTITY = ("aws_iam_", "google_service_account", "azurerm_user_assigned_identity", "azurerm_role_", "azurerm_federated")
RUNS = ("Pod", "Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job", "CronJob")


def find(project, cluster, value, strings) -> dict[str, list[str]]:
    """{identity: what works as it}. `value` and `strings` are those of doubt.py."""
    out = {}
    if project:
        who, holders = {}, {}
        for r in project.resources:
            if r["type"] in ("aws_iam_role", "google_service_account", "azurerm_user_assigned_identity"):
                name = f"serviceAccount:{value(r, 'email')}" if r["type"].startswith("google") else value(
                    r, "arn" if r["type"].startswith("aws") else "principal_id")
                who |= {str(value(r, k)): name for k in ("arn", "email", "id", "principal_id") if value(r, k)}
            elif r["type"] == "aws_iam_instance_profile":
                holders[str(r["values"].get("name"))] = str(r["values"].get("role")).rsplit("/", 1)[-1]
        by_name = {a.rsplit("/", 1)[-1]: a for a in who.values() if str(a).startswith("arn:")}
        for r in project.resources:
            if r["type"].startswith(IDENTITY) or "_iam_" in r["type"] or r["type"].endswith("_policy"):
                continue
            found = {who[s] for s in strings(r["values"]) if s in who}
            profile = str(r["values"].get("iam_instance_profile") or "")
            found |= {by_name[holders[profile]]} if holders.get(profile) in by_name else set()
            for p in found:
                out.setdefault(p, []).append(plain(r["address"]))
    for o in cluster.of(*RUNS) if cluster else ():
        name = k8s.pod_spec(o).get("serviceAccountName") or "default"
        out.setdefault(f"system:serviceaccount:{o.namespace}:{name}", []).append(o.title)
    return {p: sorted(set(rows)) for p, rows in out.items()}
