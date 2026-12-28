"""Find the decision that broke a run, and only say so when replay proves it.

1. Check the recording replays to the same failure. If not, stop.
2. Restart the agent from several points and see how often it recovers. The
   chance of success falls at the decision that did the damage.
3. The restarts that recovered contain better decisions. If the agent never
   finds one itself, an optional helper model may suggest some.
4. Confirm with fresh replays: the same run with that one decision replaced,
   against the same run with it kept. Everything else is equal, so a fix that
   only looks good because a retry would have worked anyway does not pass.
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Any, Callable

from .model import ModelError
from .replay import BlockedTool, CheckError, Harness, ReplayDrift, replay
from .stats import fisher_greater, wilson
from .trace import UNJUDGED, Run, action_key, describe

CONFIRMED = "confirmed"
UNCONFIRMED = "no_single_step"
BEYOND = "beyond_agent"
NOT_REPLAYABLE = "not_replayable"
UNSTABLE = "unstable"
BUDGET = "out_of_budget"

EXPLAIN = {
    CONFIRMED: "This decision broke the run. Replace it, let the agent carry on, and the run succeeds more often than luck explains.",
    UNCONFIRMED: "No single decision can be proven to be the cause.",
    BEYOND: "The agent did not recover from any point, so it probably cannot do this task yet.",
    NOT_REPLAYABLE: "The run could not be repeated faithfully, so nothing can be proven.",
    UNSTABLE: "Repeating the exact same decisions sometimes succeeds. The tools or the check are unstable.",
    BUDGET: "The replay budget ran out before a cause was proven.",
}


@dataclass
class Settings:
    samples: int = 8          # restarts per point while searching
    confirm: int = 12         # fresh replays per arm when confirming; half may be enough
    confirm_more: int = 24    # added to each arm once if the first look is promising but not enough
    grid: int = 7             # points compared at once; longer runs are narrowed in rounds
    candidates: int = 3       # how many suspects may be put to the confirming test
    alpha: float = 0.05       # chance of a false confirmation, shared by the suspects
    min_effect: float = 0.2   # smallest gain in success rate worth calling a cause
    helper_steps: int = 8     # how many steps a helper model is asked about
    max_replays: int = 600
    workers: int = 8


@dataclass
class Proof:
    step: int
    fix: dict
    fixed_passes: int
    fixed_runs: int
    kept_passes: int
    kept_runs: int
    p_value: float
    confirmed: bool
    found_by: str = "agent"
    repaired: list[dict] = field(default_factory=list)  # the whole conversation of a run the fix saved

    @property
    def gain(self) -> float:
        return self.fixed_passes / max(1, self.fixed_runs) - self.kept_passes / max(1, self.kept_runs)


@dataclass
class Diagnosis:
    run_id: str
    verdict: str
    detail: str = ""
    step: int | None = None
    curve: list[dict] = field(default_factory=list)
    proofs: list[Proof] = field(default_factory=list)
    replays: int = 0
    model_calls: int = 0

    @property
    def confirmed(self) -> bool:
        return self.verdict == CONFIRMED

    @property
    def proof(self) -> Proof | None:
        return next((p for p in self.proofs if p.confirmed), None)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["explanation"] = EXPLAIN[self.verdict]
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Diagnosis":
        data = {k: v for k, v in data.items() if k != "explanation"}
        data["proofs"] = [Proof(**p) for p in data["proofs"]]
        return cls(**data)


class _OutOfBudget(RuntimeError):
    pass


class Prober:
    """Runs replays in parallel, counts them, and never reuses a random seed."""

    def __init__(self, harness: Harness, run: Run, model, settings: Settings, seed: int = 1):
        self.harness, self.run, self.model, self.settings = harness, run, model, settings
        self.replays = self.model_calls = 0
        self._seed = seed * 100_000
        self._lock = threading.Lock()

    def _one(self, job: tuple[int, dict | None, int]) -> Run:
        keep, force, seed = job
        branch = replay(self.harness, self.run, self.model, keep, force, seed)
        with self._lock:
            self.model_calls += sum(not s.replayed for s in branch.steps)
        return branch

    def batch(self, jobs: list[tuple[int, dict | None, int]]) -> list[list[Run]]:
        """For each (keep, force, count), that many independent replays."""
        needed = sum(count for _, _, count in jobs)
        if self.replays + needed > self.settings.max_replays:
            raise _OutOfBudget
        self.replays += needed
        flat, owners = [], []
        for owner, (keep, force, count) in enumerate(jobs):
            for _ in range(count):
                self._seed += 1
                flat.append((keep, force, self._seed))
                owners.append(owner)
        grouped: list[list[Run]] = [[] for _ in jobs]
        with ThreadPoolExecutor(self.settings.workers) as pool:
            for owner, branch in zip(owners, pool.map(self._one, flat)):
                grouped[owner].append(branch)
        return grouped


def _passes(branches: list[Run]) -> int:
    return sum(b.passed for b in branches)


def _confirm(prober: Prober, step: int, fix: dict, alpha: float, found_by: str) -> Proof:
    """Compare the run with the decision replaced against the run with it kept.

    A clear answer stops early. The looks at the data share ``alpha`` equally, so
    looking more than once does not make a false confirmation more likely.
    """
    settings = prober.settings
    first = max(1, settings.confirm // 2)
    looks = [n for n in (first, settings.confirm - first, settings.confirm_more) if n]
    a = b = n = 0
    repaired: list[dict] = []
    for number, extra in enumerate(looks):
        fixed, kept = prober.batch([(step, fix, extra), (step + 1, None, extra)])
        a, b, n = a + _passes(fixed), b + _passes(kept), n + extra
        saved = next((r for r in fixed if r.passed), None)
        if saved and not repaired:
            repaired = saved.steps[-1].messages + [saved.steps[-1].response]
        p, gain = fisher_greater(a, n, b, n), (a - b) / n
        good = p <= alpha / len(looks) and gain >= settings.min_effect
        hopeless = gain <= 0 if number == 0 else gain < settings.min_effect / 2
        if good or hopeless:
            break
    return Proof(step, fix, a, n, b, n, p, good, found_by, repaired)


def _search(prober: Prober, length: int) -> dict[int, list[Run]]:
    """Sample recovery rates, narrowing towards the largest fall on long runs."""
    settings = prober.settings
    seen: dict[int, list[Run]] = {}
    low, high = 0, length
    while True:
        width = high - low
        points = sorted({low + round(width * i / settings.grid) for i in range(settings.grid + 1)})
        fresh = [p for p in points if p not in seen and p < length]
        for point, branches in zip(fresh, prober.batch([(p, None, settings.samples) for p in fresh])):
            seen[point] = branches
        if width <= settings.grid:
            return seen

        def rate(point):
            return _passes(seen[point]) / len(seen[point]) if point in seen else 0.0

        # Ties go to the later interval: after the damage the rate stays low,
        # so an equal earlier fall would have to be followed by a recovery.
        low, high = max(zip(points, points[1:]), key=lambda pair: (rate(pair[0]) - rate(pair[1]), pair[0]))


def _suspects(run: Run, seen: dict[int, list[Run]]) -> list[tuple[int, dict]]:
    """Steps ranked by how much better the agent did when it chose differently there.

    Each comes with the alternative decision that recovered most reliably.
    """
    ranked = []
    for step, branches in seen.items():
        after = seen.get(step + 1, [])
        if step + 1 < len(run.steps) and not after:
            continue
        kept = _passes(after) / len(after) if after else 0.0
        original = action_key(run.steps[step].response)
        options: dict[str, list[Run]] = {}
        for branch in branches:
            if len(branch.steps) > step:
                key = action_key(branch.steps[step].response)
                if key != original:
                    options.setdefault(key, []).append(branch)
        if not options:
            continue
        # Shrink towards one half so that 1 of 1 does not outrank 6 of 7.
        best = max(options.values(), key=lambda b: (_passes(b) + 1) / (len(b) + 2))
        if _passes(best):
            score = (_passes(best) + 1) / (len(best) + 2) - kept
            ranked.append((score, step, best[0].steps[step].response))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [(step, fix) for score, step, fix in ranked if score > 0]


def _helper_suspects(prober: Prober, helper: Callable, tried: set) -> list[tuple[int, dict]]:
    """Ask a helper model what it would have done, then see which ideas recover."""
    run, limit = prober.run, prober.settings.helper_steps
    count = len(run.steps)
    points = sorted({round(i * (count - 1) / max(1, min(count, limit) - 1)) for i in range(min(count, limit))})
    ideas = []
    for step in points:
        for fix in helper(run, step):
            if action_key(fix) != action_key(run.steps[step].response) and (step, action_key(fix)) not in tried:
                ideas.append((step, fix))
    if not ideas:
        return []
    results = prober.batch([(step, fix, 4) for step, fix in ideas])
    ranked = sorted(((_passes(r), -step, i) for i, ((step, _), r) in enumerate(zip(ideas, results)) if _passes(r)),
                    reverse=True)
    return [ideas[i] for _, _, i in ranked]


def diagnose(harness: Harness, run: Run, model, settings: Settings | None = None,
             helper: Callable | None = None, seed: int = 1) -> Diagnosis:
    """Diagnose a failed run. ``helper(run, step)`` may return suggested decisions."""
    settings = settings or Settings()
    if run.passed:
        raise ValueError("this run passed; there is nothing to diagnose")
    if run.status == UNJUDGED:
        raise ValueError("nobody has said yet whether this run went well; mark it as right or wrong first")
    if run.source != "recorded":
        return Diagnosis(run.id, NOT_REPLAYABLE, "This run was captured from outside, so its agent and tools cannot be run again. "
                         "`faultline guess` can name a likely step. For proof, describe the agent with `faultline init`.")
    if not run.steps:
        return Diagnosis(run.id, NOT_REPLAYABLE, "the run has no recorded steps")
    prober = Prober(harness, run, model, settings, seed)
    result = Diagnosis(run.id, UNCONFIRMED)
    try:
        repeats = prober.batch([(len(run.steps), None, 2)])[0]
        if _passes(repeats):
            result.verdict = UNSTABLE
            if any(r.name in harness.irreversible for s in run.steps for r in s.results):
                result.verdict = NOT_REPLAYABLE
                result.detail = "the check depends on a tool that cannot be run again"
            return result
        seen = _search(prober, len(run.steps))
        for point in sorted(seen):
            wins, n = _passes(seen[point]), len(seen[point])
            low, high = wilson(wins, n)
            result.curve.append({"step": point, "passes": wins, "runs": n, "low": low, "high": high})
        result.curve.append({"step": len(run.steps), "passes": 0, "runs": len(repeats), "low": 0.0, "high": 0.0})

        rounds = 2 if helper else 1
        alpha = settings.alpha / (settings.candidates * rounds)
        suspects = [(s, f, "agent") for s, f in _suspects(run, seen)[:settings.candidates]]
        tried = set()
        for round_number in range(rounds):
            if round_number:
                suspects = [(s, f, "helper") for s, f in
                            _helper_suspects(prober, helper, tried)[:settings.candidates]]
            for step, fix, found_by in suspects:
                tried.add((step, action_key(fix)))
                proof = _confirm(prober, step, fix, alpha, found_by)
                result.proofs.append(proof)
                if proof.confirmed:
                    result.verdict, result.step = CONFIRMED, step
                    result.detail = (f"step {step + 1}: {describe(fix)} instead of "
                                     f"{describe(run.steps[step].response)}")
                    return result
        if not result.proofs and not any(p["passes"] for p in result.curve):
            result.verdict = BEYOND
    except (ReplayDrift, BlockedTool, CheckError) as err:
        result.verdict, result.detail = NOT_REPLAYABLE, str(err)
    except _OutOfBudget:
        result.verdict = BUDGET
    finally:
        result.replays, result.model_calls = prober.replays, prober.model_calls
    return result


def try_fix(harness: Harness, run: Run, model, step: int, fix: dict,
            settings: Settings | None = None, seed: int = 7) -> Proof:
    """Put one person's idea to the same confirming test."""
    settings = settings or Settings()
    if action_key(fix) == action_key(run.steps[step].response):
        raise ValueError("that is what the agent already did")
    return _confirm(Prober(harness, run, model, settings, seed), step, fix, settings.alpha, "person")


def model_helper(model, reveal_reason: bool = True) -> Callable:
    """A helper that asks another (usually stronger) model for its own decision."""

    def suggest(run: Run, step: int) -> list[dict]:
        recorded = run.steps[step]
        messages = list(recorded.messages)
        if reveal_reason and run.reason:
            note = (f"\n\nA previous attempt at this task failed: {run.reason}. "
                    "Choose the next action carefully.")
            for i in range(len(messages) - 1, -1, -1):
                if messages[i]["role"] == "user":
                    content = messages[i]["content"]
                    more = [*content, {"type": "text", "text": note}] if isinstance(content, list) else (content or "") + note
                    messages[i] = {**messages[i], "content": more}
                    break
        try:
            reply = model(messages, tools=recorded.tools or None, seed=step)
        except ModelError:
            return []
        return [{k: v for k, v in reply.items() if not k.startswith("_")}]

    return suggest
