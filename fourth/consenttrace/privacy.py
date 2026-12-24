"""Differential privacy accounting in Renyi DP, for adding or removing one person."""

import math

ORDERS = tuple(range(2, 65)) + (80, 96, 128, 192, 256)


def _logsumexp(values):
    top = max(values)
    return top + math.log(sum(math.exp(v - top) for v in values))


def rdp_sampled_gaussian(q, sigma, order):
    """One Poisson-sampled Gaussian step (Mironov, Talwar and Zhang 2019, integer orders)."""
    if q == 0:
        return 0.0
    if q == 1:
        return order / (2 * sigma**2)
    terms = [
        math.lgamma(order + 1) - math.lgamma(k + 1) - math.lgamma(order - k + 1)
        + (order - k) * math.log1p(-q) + k * math.log(q)
        + (k * k - k) / (2 * sigma**2)
        for k in range(order + 1)
    ]
    return max(0.0, _logsumexp(terms) / (order - 1))


def epsilon(events, delta):
    """Epsilon of a sequence of (q, sigma, count) events at the given delta."""
    events = [e for e in events if e[2]]
    if not events:
        return 0.0
    best = math.inf
    for order in ORDERS:
        rdp = sum(n * rdp_sampled_gaussian(q, s, order) for q, s, n in events)
        eps = rdp + math.log1p(-1 / order) - math.log(delta * order) / (order - 1)
        best = min(best, eps)
    return max(0.0, best)


def model_epsilon(contract, rounds_run, synth_runs=0):
    """What someone who sees every released model learns about one person.

    This may use subsampling amplification, because batch membership is hidden from them.
    """
    p = contract["privacy"]
    events = [(p["sampleRate"], p["noiseMultiplier"], rounds_run)]
    if synth_runs:
        events.append((1.0, contract["synthetic"]["noiseMultiplier"], synth_runs))
    return epsilon(events, p["delta"])


def auditor_epsilon(contract, max_participations, synth_runs=0):
    """The same loss for someone who can also read which batches a person was in.

    Batch receipts reveal the sampling, so amplification no longer applies to that reader.
    """
    p = contract["privacy"]
    events = [(1.0, p["noiseMultiplier"], max_participations)]
    if synth_runs:
        events.append((1.0, contract["synthetic"]["noiseMultiplier"], synth_runs))
    return epsilon(events, p["delta"])
