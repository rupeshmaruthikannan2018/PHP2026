"""What other tools say about the same permissions. They never remove anything here: agreement is noted, a contradiction goes to a person.

  AWS IAM Access Analyzer    aws accessanalyzer get-finding-v2 ..., or list-findings-v2 for the short form
  Google role recommender    gcloud recommender recommendations list --recommender=google.iam.policy.Recommender ...
"""
from __future__ import annotations

import re

from .iam import match_action
from .refine import ASSUMED, UNUSED, USED

UNUSED_KINDS = ("UnusedPermission", "UnusedIAMRole")


def _rows(doc) -> list[dict]:
    rows = doc.get("findings", [doc]) if isinstance(doc, dict) else doc if isinstance(doc, list) else []
    return [r for r in rows if isinstance(r, dict)]


def knows(doc) -> str:
    rows = _rows(doc)
    if any("findingType" in r and "resourceOwnerAccount" in r for r in rows):
        return "aws"
    if any("operationGroups" in (r.get("content") or {}) for r in rows):
        return "gcp"
    return ""


def compare(files: list, changes) -> list[str]:
    notes = []
    for path, doc in files:
        cloud = knows(doc)
        try:
            notes += {"aws": _analyzer, "gcp": _recommender}[cloud](_rows(doc), [c for c in changes if c.cloud == cloud], path.name)
        except (KeyError, TypeError, AttributeError) as err:
            raise ValueError(f"{path} is cut off or not what the command prints ({err!r})") from None
    return notes


def _names(c, *verdicts) -> dict:
    return {d.action: d.last[:10] for d in c.decisions if d.verdict in verdicts}


def _hit(names, patterns) -> set:
    return {a for a in names if any(match_action(p, a) for p in patterns)}


def _some(names, limit=5) -> str:
    names = sorted(names)
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def _analyzer(rows, changes, file) -> list[str]:
    known, other = {p for c in changes for p in c.principals}, 0
    for r in rows:
        if r.get("status") != "ACTIVE" or r.get("findingType") not in UNUSED_KINDS:
            continue
        who, seen = r["resource"], str(r.get("analyzedAt", ""))[:10] or "an unknown day"
        if who not in known:  # the ARN names the account, so accounts cannot be mixed up
            other += 1
            continue
        name = who.rsplit("/", 1)[-1]
        idle, late = set(), {}
        for d in r.get("findingDetails") or []:
            d = d.get("unusedPermissionDetails") or {}
            service, actions = d.get("serviceNamespace"), d.get("actions")
            for a in actions or ([{"action": "*", "lastAccessed": d.get("lastAccessed")}] if service else []):
                action = a["action"] if ":" in a["action"] else f"{service}:{a['action']}"
                idle.add(action)
                if a.get("lastAccessed"):
                    late[action] = str(a["lastAccessed"])[:10]
        for c in changes:
            if who not in c.principals:
                continue
            used, gone = _names(c, USED), _names(c, UNUSED, ASSUMED)
            if r["findingType"] == "UnusedIAMRole":
                if used:
                    c.review.append(f"Access Analyzer calls {name} unused altogether (looked at on {seen}), and these logs show it "
                                    f"at work until {max(used.values())}. One of the two misses something")
                continue
            if against := _hit(used, idle):
                c.review.append(f"Access Analyzer (looked at on {seen}) calls {_some(against)} of {name} unused, and these logs show "
                                "the use. Both keep different spans of time, so look at the dates")
            since = c.scope.get("from", "9999")
            if was := {a for a in gone for p, day in late.items() if match_action(p, a) and day >= since}:
                c.review.append(f"Access Analyzer saw {name} use {_some(was)} in the time these logs cover, and the logs do not "
                                "show it")
            if same := _hit(gone, idle):
                c.notes.append(f"Access Analyzer (looked at on {seen}) also calls {len(same)} of the {len(gone)} removed "
                               "permissions unused")
    return [f"{file}: {other} findings of Access Analyzer are about identities this run changes nothing for"] if other else []


def _recommender(rows, changes, file) -> list[str]:
    from .gcp import _lower, predefined
    other = 0
    for r in rows:
        if (r.get("stateInfo") or {}).get("state", "ACTIVE") != "ACTIVE":
            continue
        role = who = project = ""
        instead = []
        for op in (o for g in r["content"]["operationGroups"] for o in g.get("operations") or []):
            filters = op.get("pathFilters") or {}
            named = next((v for k, v in filters.items() if k.endswith("/role")), "")
            member = next((v for k, v in filters.items() if "/members" in k), "") or op.get("value")
            if op.get("action") == "remove":
                role, who, project = named, _lower(str(member)), str(op.get("resource", "")).rsplit("/", 1)[-1]
            elif op.get("action") == "add":
                instead.append(named)
        when = str(r.get("lastRefreshTime", ""))[:10] or "an unknown day"
        mine = [c for c in changes if getattr(c.source, "role", None) == role and who in c.principals and
                c.source.rows[0]["values"].get("project") in (None, project)]
        other += not mine
        for c in mine:
            used = set(_names(c, USED))
            if not instead and used:
                c.review.append(f"Google suggests to take {role} away altogether (as of {when}), and these logs show "
                                f"{_some(used)} in use")
                continue
            held = [predefined(x) for x in instead]
            lacks = used - set().union(*held) if held and all(h is not None for h in held) else set()
            if lacks:
                c.review.append(f"Google suggests {', '.join(instead)} instead (as of {when}), which would not allow {_some(lacks)}, "
                                "and these logs show that in use")
            else:
                c.notes.append(f"Google's own recommender also wants this role gone (as of {when})" + (
                    f" and suggests {', '.join(instead)}" if instead else ""))
    return [f"{file}: {other} recommendations are about grants this run changes nothing for"] if other else []


# ---- what a program is known to need ---------------------------------------------
def needs(doc_or_text) -> list[str]:
    """Permissions from an IAM policy, from IAM Policy Autopilot, from Access Analyzer's generated policy, or one per line."""
    import json
    if isinstance(doc_or_text, str):
        try:
            doc = json.loads(doc_or_text)
        except ValueError:
            return [x for line in doc_or_text.splitlines() if (x := line.split("#")[0].strip())]
    else:
        doc = doc_or_text
    if isinstance(doc, list):
        return [str(x) for x in doc]
    found = [p.get("Policy", p) for p in doc.get("Policies") or []] or [
        json.loads(p["policy"]) for p in (doc.get("generatedPolicyResult") or {}).get("generatedPolicies") or []] or [doc]
    out = []
    for p in found:
        some = p.get("Statement") or []
        for s in some if isinstance(some, list) else [some]:
            if s.get("Effect") == "Allow":
                actions = s.get("Action") or []
                out += actions if isinstance(actions, list) else [actions]
    return list(dict.fromkeys(out))


def declared(wanted: dict, changes) -> list[str]:
    """`wanted`: {name of an identity: permissions its program is known to need}. Such a hint can stop a removal, never cause one."""
    found = set()
    for c in changes:
        for who in c.principals:
            for name, names in wanted.items():
                if name != who and name != re.split(r"[/:]", who)[-1] and name != re.split(r"[/:]", who)[-1].split("@")[0]:
                    continue
                found.add(name)
                gone = {a for a in _names(c, UNUSED, ASSUMED) if any(match_action(p, a) for p in names)}
                if gone:
                    c.review.append(f"the program behind {name} is said to need {_some(gone)}, which these logs do not show. Keep it, or "
                                    "ask the owner whether that part still runs")
    return [f"Nothing is changed for {n}, so what its program needs did not matter" for n in sorted(set(wanted) - found)]
