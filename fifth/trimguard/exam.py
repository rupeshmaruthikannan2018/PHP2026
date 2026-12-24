"""Jobs whose needs are known, to find out how often a hint is right.

AWS publishes a managed policy for each of its narrow jobs, and that says what the job needs. Half of its permissions
play "used". The other half is mixed with twice as many others of the same services that the policy does
not hold, and plays "removed". The right picks are the ones from the policy. A pick outside it may still be
sensible, so this counts low.
"""
from __future__ import annotations

import random

from . import catalog
from .iam import expand, parse_policy
from .kin import near

JOBS, SEED = 24, 2026
PASS, ENOUGH = 0.75, 10  # share of picks that must be right, and how many picks it takes to tell


def cases(count: int, seed: int) -> list:
    """(name, used, removed, the removed ones the job really needs) for each job."""
    r, out = random.Random(seed), []
    for arn, doc in sorted(catalog.managed_policies().items()):
        held = sorted({a for s in parse_policy(doc) if s.effect == "Allow" and s.actions for a in expand(s)})
        services = {a.split(":")[0] for a in held}
        plain = all("*" not in a for s in parse_policy(doc) for a in s.actions)
        if plain and 8 <= len(held) <= 24 and len(services) <= 3:
            out.append((arn.rsplit("/", 1)[-1], held, services))
    r.shuffle(out)
    made = []
    for name, held, services in out[:count]:
        mixed = held[:]
        r.shuffle(mixed)
        used, right = mixed[:len(mixed) // 2], mixed[len(mixed) // 2:][:8]
        others = sorted({a for s in services for a in expand(parse_policy(
            {"Statement": [{"Effect": "Allow", "Action": f"{s}:*", "Resource": "*"}]})[0])} - set(held))
        wrong = r.sample(others, min(len(others), 2 * len(right)))
        if len(wrong) == 2 * len(right):
            made.append((name, sorted(used), sorted(right + wrong), set(right)))
    return made


def sit(pick, workers) -> dict:
    """Let `pick(used, listed)` answer the exam. {"jobs", "picked", "right", "passed"}"""
    asked = [(used, listed, right) for _, used, removed, right in cases(JOBS, SEED) if (listed := near(used, removed))]
    answers = list(workers.map(lambda x: pick(x[0], x[1]) or [], asked))
    picked = sum(map(len, answers))
    right = sum(len(set(a) & x[2]) for a, x in zip(answers, asked))
    return {"jobs": len(asked), "picked": picked, "right": right, "passed": picked >= ENOUGH and right >= PASS * picked}
