"""Removed permissions that look like part of the same job as the used ones. A fixed rule, no model.

Logs cannot show a yearly clean-up, but whoever creates network interfaces will delete them one day. A removed
permission is kin when every word that says what it is about also appears in a used permission of the same
service, and for one that changes something, in a used one that changes something. It is a hint for the question to
ask, never a reason to keep or to remove. `tools/eval_advice.py` measures how often it is right.
"""
from __future__ import annotations

import re

from .iam import LOOKS, rank

SHOWN, NEAR = 6, 24
_VERBS = set("""create delete get list describe update put action write read set add remove start stop microsoft batch
    modify for with all the watch patch""".split())


def _parts(permission: str) -> tuple[str, str]:
    """(service, the rest)"""
    if " " in permission:  # Kubernetes: "delete pods/exec"
        return "kubernetes", permission.split(" ", 1)[1]
    service, _, rest = permission.removeprefix("Microsoft.").replace("/", ":").replace(".", ":", 1).partition(":")
    return service.lower(), rest


def service(permission: str) -> str:
    return _parts(permission)[0]


def words(permission: str) -> set:
    """What a permission is about: ec2:DeleteNetworkInterface -> {network, interface}."""
    found = re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", _parts(permission)[1])
    return {w.lower().removesuffix("s") for w in found if len(w) > 2} - _VERBS


def subjects(used) -> set:
    return {(service(u), w) for u in used for w in words(u)}


def kin(used, removed) -> list:
    seen, changed = subjects(used), subjects(u for u in used if not LOOKS.search(u))
    return sorted({p for p in removed if words(p) and all(
        (service(p), w) in (seen if LOOKS.search(p) else changed) for w in words(p))}, key=rank)


def near(used, removed) -> list:
    """Removed permissions of the services in use that are not kin, closest first. A model may be asked about these.

    A job that only looks at a service is not matched with permissions that change it."""
    about, services = subjects(used), {service(u) for u in used}
    changed = {service(u) for u in used if not LOOKS.search(u)}
    found = set(kin(used, removed))

    def far(p):
        shared = sum((service(p), w) in about for w in words(p))
        return -shared / (len(words(p)) or 1), *rank(p)
    return sorted((p for p in set(removed) - found if service(p) in (services if LOOKS.search(p) else changed)), key=far)[:NEAR]


def split(decisions) -> tuple[list, list]:
    """(used, removed) names among the decisions of one change."""
    names = {v: [d.action for d in decisions if d.verdict == v and "*" not in d.action] for v in ("used", "unused", "assumed")}
    return names["used"], names["unused"] + names["assumed"]
