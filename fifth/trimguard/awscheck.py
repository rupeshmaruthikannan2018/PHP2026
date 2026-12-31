"""Ask AWS itself. Its policy simulator reads the old and the new policy, and says for each logged request whether it would work.

`iam:SimulateCustomPolicy` changes nothing and costs nothing. The policies and the names of resources leave this machine for the
AWS account the `aws` command is signed in to, which is why this only happens with --aws-check.
"""
from __future__ import annotations

import json
import subprocess
from collections import defaultdict

LIMIT = 200  # requests per change
AT_ONCE = 50


def _simulate(statements, actions: list[str], resource: str) -> dict[str, bool]:
    policy = json.dumps({"Version": "2012-10-17", "Statement": [s.to_json() for s in statements]}, separators=(",", ":"))
    ask = {"PolicyInputList": [policy], "ActionNames": actions, "ResourceArns": [resource]}
    try:
        run = subprocess.run(["aws", "iam", "simulate-custom-policy", "--output", "json", "--cli-input-json", json.dumps(ask)],
                             capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        raise RuntimeError("--aws-check needs the aws command, signed in to any account") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("the AWS policy simulator gave no answer in two minutes") from None
    if run.returncode:
        raise RuntimeError(f"the AWS policy simulator refused: {run.stderr.strip()[-300:]}")
    return {r["EvalActionName"].lower(): r["EvalDecision"] == "allowed" for r in json.loads(run.stdout)["EvaluationResults"]}


def check(changes, usage) -> str:
    """Blocks every change after which a logged request would not work although it did before. Returns what was done."""
    asked = 0
    for c in changes:
        if c.cloud != "aws" or c.blocked or c.kind in ("harden", "quarantine", "lift", "repair") or not c.pairs:
            continue
        who, wanted = set(c.principals), defaultdict(set)
        names = {d.action for d in c.decisions if d.verdict == "used"}
        for p, action, resource in sorted(usage.seen, key=str):
            if p in who and action in names and sum(map(len, wanted.values())) < LIMIT:
                wanted[resource or "*"].add(action)
        lost, sure = [], 0
        for resource, actions in wanted.items():
            some = sorted(actions)
            for i in range(0, len(some), AT_ONCE):
                part = some[i:i + AT_ONCE]
                for old, new in c.pairs:
                    before = _simulate(old, part, resource)
                    after = _simulate(new, part, resource) if new else {}
                    asked += len(part)
                    sure += sum(before.values())
                    lost += [f"{a} on {resource}" for a in part if before.get(a.lower()) and not after.get(a.lower())]
        if lost and len(c.pairs) == 1:
            more = f", and {len(lost) - 1} more" if len(lost) > 1 else ""
            c.blocked = f"AWS's own simulator says that {lost[0]} would stop working{more}"
        elif lost:
            c.review.append(f"AWS's own simulator says that {lost[0]} would stop working in one of the places this code runs in")
        elif sure:
            c.notes.append(f"AWS's own policy simulator agrees: {sure} logged requests that worked before still work")
        elif wanted:
            c.notes.append("AWS's own policy simulator could not judge the logged requests, because conditions or other policies decide")
    return f"Asked the AWS policy simulator about {asked} requests"
