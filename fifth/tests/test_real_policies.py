"""Shrink real AWS managed policies against random usage and check the promises hold.

TRIMGUARD_FULL=1/1 runs all of them instead of a sample, TRIMGUARD_FULL=2/4 the second quarter.
"""
import os
import random
from types import SimpleNamespace

import pytest

from trimguard import catalog
from trimguard.events import Usage
from trimguard.iam import Principal, allows, expand, parse_policy
from trimguard.prove import never_wider
from trimguard.refine import BLIND, KEEP, USED, Refiner, Settings
from trimguard.visibility import Coverage

ME = "arn:aws:iam::111122223333:role/x"
ALL = sorted(catalog.managed_policies())
if os.environ.get("TRIMGUARD_FULL"):
    part, parts = map(int, os.environ["TRIMGUARD_FULL"].split("/"))
    PICK = ALL[part - 1::parts]
else:
    PICK = random.Random(3).sample(ALL, 60)


def concrete(pattern: str) -> str:
    """One real-looking ARN that fits a pattern."""
    parts = pattern.split(":", 5)
    if len(parts) == 6:
        parts[1] = parts[1].replace("*", "aws")
        parts[3] = parts[3].replace("*", "us-east-1")
        parts[4] = parts[4].replace("*", "111122223333")
    return ":".join(parts).replace("*", "thing").replace("?", "x")


@pytest.mark.parametrize("arn", PICK, ids=lambda a: a.rsplit("/", 1)[-1])
def test_promises_hold(arn):
    rng = random.Random(arn)
    old = parse_policy(catalog.managed_policies()[arn])
    grants = sorted({a for s in old if s.effect == "Allow" for a in expand(s) if catalog.canonical(a)})
    usage = Usage()
    for a in rng.sample(grants, min(len(grants), 6)):
        shapes = catalog.resource_patterns(a)
        r = concrete(rng.choice(shapes)) if shapes else "*"
        if allows(old, a, r):
            usage.add(ME, a, r, "2026-10-01T00:00:00Z")
    project = SimpleNamespace(principals={ME: Principal(ME, "role", "x", "x")}, resources=[], managed=[], modules=[])
    refiner = Refiner(project, usage, Coverage.default(), Settings())
    used = refiner.evidence([ME])
    new, kept = [], set()
    for s in old:
        if s.effect != "Allow":
            new.append(s)
            continue
        verdicts = refiner.judge([s], [ME], used)
        kept |= {d.action for d in verdicts if d.verdict in (USED, BLIND, KEEP)}
        new += refiner.groups(s, verdicts, used, {})
    proof = never_wider(old, new)
    assert proof["proved"], proof
    for a, resources in used.items():
        for r in resources:
            assert allows(new, a, r), (a, r)
    left = {a for s in new if s.effect == "Allow" for a in expand(s)}
    assert left == kept
