"""The little statistics this needs, without dependencies."""
from __future__ import annotations

from math import comb, sqrt


def wilson(passes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% interval for a pass rate; behaves at 0/n and n/n."""
    if n == 0:
        return 0.0, 1.0
    p = passes / n
    centre = p + z * z / (2 * n)
    spread = z * sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    scale = 1 + z * z / n
    return max(0.0, (centre - spread) / scale), min(1.0, (centre + spread) / scale)


def fisher_greater(a: int, n1: int, b: int, n2: int) -> float:
    """One-sided Fisher exact test: how likely is a/n1 this far above b/n2 by luck?"""
    total, passes = n1 + n2, a + b
    top = min(n1, passes)
    return sum(comb(n1, x) * comb(n2, passes - x) for x in range(a, top + 1)
               if passes - x <= n2) / comb(total, passes)
