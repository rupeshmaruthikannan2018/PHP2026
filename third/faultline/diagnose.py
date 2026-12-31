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
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from typing import Callable

from .model import LimitReached, Meter, ModelError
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


CLEAR = 0.5  # a difference in success rate that a few restarts are enough to see


@dataclass
class Settings:
    first: int = 4            # restarts per point at first; enough when the fall is clear
    samples: int = 8          # restarts per point when it is not
    repeats: int = 20         # exact repeats to see whether the outcome is stable; these ask no model
    confirm: int = 12         # fresh replays per arm when confirming; half may be enough
    confirm_more: int = 24    # added to each arm once if the first look is promising but not enough
    grid: int = 7             # points compared at once; longer runs are narrowed in rounds
    candidates: int = 3       # how many suspects may be put to the confirming test
    alpha: float = 0.05       # chance of a false confirmation, shared by the suspects
    min_effect: float = 0.2   # smallest gain in success rate worth calling a cause
    helper_steps: int = 8     # how many steps a helper model is asked about
    max_replays: int = 600
    max_calls: int | None = None     # most model calls one diagnosis may make
    max_cost: float | None = None    # most money it may cost, in the currency of the price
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
    tokens: int = 0
    tokens_in: int = 0
    made: dict = field(default_factory=dict)  # settings, seed and versions it was made with
    notes: list[str] = field(default_factory=list)  # what should be known when reading it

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

    def __init__(self, harness: Harness, run: Run, model, settings: Settings, seed: int = 1, price: tuple | None = None):
        self.meter = Meter(settings.max_calls, settings.max_cost, price)
        self.harness, self.run, self.model, self.settings = harness, run, self.meter.wrap(model), settings
        self.replays = 0
        self.made: dict = {}
        self.seen: dict[int, list[Run]] = {}  # restarts of the search, by point
        self._seed = seed * 100_000
        self._lock = threading.Lock()

    def _one(self, job: tuple[int, dict | None, int]) -> Run:
        keep, force, seed = job
        branch = replay(self.harness, self.run, self.model, keep, force, seed)
        with self._lock:
            self.made = branch.made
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
        pool = ThreadPoolExecutor(self.settings.workers)
        try:
            for owner, branch in zip(owners, pool.map(self._one, flat)):
                grouped[owner].append(branch)
        finally:
            pool.shutdown(cancel_futures=True)  # after a problem the rest would only cost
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


def _look(prober: Prober, seen: dict[int, list[Run]], points: list[int], enough: int) -> None:
    """Restart from each point until it has been tried ``enough`` times."""
    jobs = [(p, None, enough - len(seen.get(p, []))) for p in points if len(seen.get(p, [])) < enough]
    run = prober.run
    for (point, *_), branches in zip(jobs, prober.batch(jobs) if jobs else []):
        for branch in branches:
            seen.setdefault(point, []).append(branch)
            # A restart that happened to repeat the recorded decision is just as good a restart from the next step.
            at = point + 1
            while not run.parallel and at < min(len(run.steps), len(branch.steps)) and prober.harness.same(branch.steps[at].messages, run.steps[at].messages):
                seen.setdefault(at, []).append(branch)
                at += 1


def _search(prober: Prober, length: int) -> tuple[dict[int, list[Run]], list[int]]:
    """Sample recovery rates, narrowing towards the largest fall on long runs.

    A few restarts per point show a clear fall. Only where they do not, the
    points are tried more often before anything is concluded. Also returns the
    points of the last round, which lie next to each other.
    """
    settings = prober.settings
    first = min(settings.first, settings.samples)
    seen = prober.seen
    low, high = 0, length
    while True:
        width = high - low
        points = sorted({low + round(width * i / settings.grid) for i in range(settings.grid + 1)})
        inside = [p for p in points if p < length]

        def rate(point):
            return _passes(seen[point]) / len(seen[point]) if point in seen else 0.0

        def fall(pair):  # ties go to the later interval: after the damage the rate stays low,
            return rate(pair[0]) - rate(pair[1]), pair[0]  # so an equal earlier fall would have to be followed by a recovery

        _look(prober, seen, inside, first)
        if width <= settings.grid:
            return seen, inside
        if max(map(fall, zip(points, points[1:])))[0] < CLEAR:
            _look(prober, seen, inside, settings.samples)
        low, high = max(zip(points, points[1:]), key=fall)


def _suspects(run: Run, seen: dict[int, list[Run]], least: float = 0.0) -> list[tuple[int, dict]]:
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
    return [(step, fix) for score, step, fix in ranked if score > least]


def _so_far(run: Run, seen: dict[int, list[Run]], proofs: list[Proof]) -> str:
    """Where to look when the budget ended before anything was proven."""
    for step, fix in _suspects(run, seen):
        before, after = seen[step], seen.get(step + 1, [])
        if after and not any(p.step == step for p in proofs):
            return (f". Not proven, but worth a look: step {step + 1}. The agent recovered {_passes(before)} of {len(before)} times "
                    f"when restarted before it, and {_passes(after)} of {len(after)} times after it")
    return ""


def _helper_suspects(prober: Prober, helper: Callable, tried: set) -> list[tuple[int, dict]]:
    """Ask a helper model what it would have done, then see which ideas recover."""
    run, limit = prober.run, prober.settings.helper_steps
    count = len(run.steps)
    points = sorted({round(i * (count - 1) / max(1, min(count, limit) - 1)) for i in range(min(count, limit))})
    ideas = []
    for step in points:
        prober.meter.take()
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
             helper: Callable | None = None, seed: int = 1, price: tuple | None = None) -> Diagnosis:
    """Diagnose a failed run. ``helper(run, step)`` may return suggested decisions.

    ``price`` is what a million tokens cost to read and to write, for a limit on money.
    """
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
    prober = Prober(harness, run, model, settings, seed, price)
    result = Diagnosis(run.id, UNCONFIRMED)
    started = time.monotonic()
    try:
        repeats: list[Run] = []
        for extra in (2, settings.repeats - 2):  # two show most problems at once
            if extra > 0 and not _passes(repeats):
                repeats += prober.batch([(len(run.steps), None, extra)])[0]
        if _passes(repeats):
            result.verdict = UNSTABLE
            if any(r.name in harness.irreversible for s in run.steps for r in s.results):
                result.verdict = NOT_REPLAYABLE
                result.detail = "the check depends on a tool that cannot be run again"
            else:
                result.detail = f"{_passes(repeats)} of {len(repeats)} exact repeats succeeded"
            return result
        rounds = 2 if helper else 1
        alpha = settings.alpha / (settings.candidates * rounds)
        tried: set = set()

        def prove(suspects: list[tuple[int, dict]], found_by: str, left: int) -> bool:
            for step, fix in [s for s in suspects if (s[0], action_key(s[1])) not in tried][:left]:
                tried.add((step, action_key(fix)))
                proof = _confirm(prober, step, fix, alpha, found_by)
                result.proofs.append(proof)
                if proof.confirmed:
                    result.verdict, result.step = CONFIRMED, step
                    result.detail = f"step {step + 1}: {describe(fix)} instead of {describe(run.steps[step].response)}"
                    return True
            return False

        try:
            seen, near = _search(prober, len(run.steps))
            # A clear suspect goes to the proof straight away. Only without one are the points tried more often.
            # Either way no more than ``candidates`` are put to the test, so ``alpha`` holds.
            if prove(_suspects(run, seen, CLEAR), "agent", settings.candidates):
                return result
            _look(prober, seen, near, settings.samples)
            if prove(_suspects(run, seen), "agent", settings.candidates - len(result.proofs)):
                return result
        finally:
            for point in sorted(prober.seen):
                wins, n = _passes(prober.seen[point]), len(prober.seen[point])
                low, high = wilson(wins, n)
                result.curve.append({"step": point, "passes": wins, "runs": n, "low": low, "high": high})
            low, high = wilson(0, len(repeats))
            result.curve.append({"step": len(run.steps), "passes": 0, "runs": len(repeats), "low": low, "high": high})
        if helper and prove(_helper_suspects(prober, helper, tried), "helper", settings.candidates):
            return result
        if not result.proofs and not any(p["passes"] for p in result.curve):
            result.verdict = BEYOND
    except (ReplayDrift, BlockedTool, CheckError) as err:
        result.verdict, result.detail = NOT_REPLAYABLE, str(err)
    except _OutOfBudget:
        result.verdict, result.detail = BUDGET, f"the limit of {settings.max_replays} replays is reached" + _so_far(run, prober.seen, result.proofs)
    except LimitReached as err:
        result.verdict, result.detail = BUDGET, str(err) + _so_far(run, prober.seen, result.proofs)
    finally:
        result.replays, result.model_calls = prober.replays, prober.meter.calls
        result.tokens, result.tokens_in = prober.meter.tokens, prober.meter.tokens_in
        result.made = {**prober.made, "seed": seed, "settings": asdict(settings), "seconds": round(time.monotonic() - started, 1)}
        result.notes = _changed(run.made, prober.made)
    return result


def _changed(then: dict, now: dict) -> list[str]:
    """What is no longer as it was when the run was recorded. The replays ran with what is there now."""
    named = {"code": "the agent's code", "files": "the agent's folder", "command": "the command", "check": "the check", "model": "the model",
             "answered_by": "the version the model service reports", "temperature": "the temperature", "prompt": "the prompt",
             "rules": "the rules", "isolation": "the isolation"}
    return [f"{text[0].upper()}{text[1:]} changed since this run was recorded." for key, text in named.items()
            if then and now and key in then | now and then.get(key) != now.get(key) and (key != "answered_by" or key in now)]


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
