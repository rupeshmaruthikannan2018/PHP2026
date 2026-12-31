"""A numeric guarantee for risky decisions, for the case where a few stored items may be poisoned.

Idea (SMSR, arXiv 2606.12703): fetch m memories, decide n times, each time from a random k of them,
and take the majority of the decisions. If at most t of the m are poisoned, the chance that the
majority is made of runs that saw a poisoned item has a closed-form upper bound.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Callable, Hashable, Sequence
from dataclasses import dataclass
from math import comb
from typing import TypeVar

T = TypeVar("T")


def error_bound(m: int, k: int, n: int, t: int) -> float:
    """Upper bound on a poisoned majority: m fetched, k shown per run, n runs, t poisoned."""
    if not (0 < k <= m and 0 <= t <= m and n > 0 and n % 2 == 1):
        raise ValueError("need 0 < k <= m, 0 <= t <= m and an odd number of runs")
    clean = comb(m - t, k) / comb(m, k)
    return min(1.0, sum(comb(n, i) * (1 - clean) ** i * clean ** (n - i) for i in range((n + 1) // 2, n + 1)))


@dataclass(frozen=True)
class Vote:
    decision: Hashable
    share: float
    bound: float
    accepted: bool


def vote(items: Sequence[T], decide: Callable[[list[T]], Hashable], *, k: int = 5, n: int = 5,
         max_poisoned: int = 1, max_error: float = 0.25, seed: int | None = None) -> Vote:
    """Run ``decide`` on random subsets and accept only a majority with a good enough bound.

    ``decide`` must return a verdict such as "allow" or "deny", not free text. Votes over free text
    can be won by a small group of identical poisoned answers.
    """
    if not items:
        return Vote(None, 0.0, 1.0, False)
    k = min(k, len(items))
    rng = random.Random(seed) if seed is not None else random.SystemRandom()
    votes = Counter(decide(rng.sample(list(items), k)) for _ in range(n))
    decision, count = votes.most_common(1)[0]
    bound = error_bound(len(items), k, n, min(max_poisoned, len(items)))
    return Vote(decision, count / n, bound, count > n / 2 and bound <= max_error)
