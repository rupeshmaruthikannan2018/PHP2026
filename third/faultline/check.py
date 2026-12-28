"""Before spending anything: can this agent be replayed? And after a change: did it help?"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

from .replay import BlockedTool, CheckError, Harness, ReplayDrift, record, replay
from .rules import _state, sign_test
from .stats import wilson
from .trace import PASSED, Run


@dataclass
class Setup:
    problems: list[str] = field(default_factory=list)  # these stop Faultline from proving anything
    notes: list[str] = field(default_factory=list)
    runs: list[Run] = field(default_factory=list)
    calls_per_failure: int = 0
    tokens_per_failure: int = 0
    tokens_in_per_failure: int = 0

    @property
    def ready(self) -> bool:
        return not self.problems


def check_setup(harness: Harness, tasks: list, model, replays: int = 60, each: Callable[[], None] | None = None) -> Setup:
    """Record a few runs, repeat each without the model, and explain whatever does not hold.

    ``replays`` is how many a typical failure needs, used for the estimate of what a diagnosis costs.
    ``each`` is called after every task, for example to show progress.
    """
    out = Setup()

    def problem(text: str) -> None:
        if text not in out.problems:
            out.problems.append(text)

    for number, task in enumerate(tasks):
        if number and each:
            each()
        try:
            if _state(harness.world(task)) != _state(harness.world(task)):
                problem("Two fresh sandboxes for the same task are different. Make world(task) build the same one every time, "
                        "for example with a random seed taken from the task.")
        except TypeError as err:
            note = f"The sandbox cannot be compared ({err}), so checks the agent never makes will not be suggested."
            if note not in out.notes:
                out.notes.append(note)
        try:
            run = record(harness, task, model, seed=number)
        except CheckError as err:
            problem(f"{err}. Make check() cope with everything an agent may leave behind.")
            continue
        out.runs.append(run)
        if not run.steps:
            problem("The agent never called ctx.llm(...), so there is nothing to replay. Use ctx.llm instead of your own model client.")
            continue
        if "the agent crashed" in run.reason:
            out.notes.append(f"Run {number + 1} ended because {run.reason}")
        try:
            again = [replay(harness, run, model, len(run.steps)) for _ in range(2)]
        except ReplayDrift as err:
            problem(f"Repeating a run gave something else: {err}. Usually the prompt or a tool contains the time, "
                    "a random number or live data. Read such things with ctx.value(...), or make the tool answer from the sandbox.")
            continue
        except BlockedTool as err:
            problem(f"A run cannot be repeated: {err}")
            continue
        except CheckError as err:
            problem(str(err))
            continue
        if any(r.status != run.status for r in again):
            problem("The very same decisions gave another verdict when repeated. "
                    "check() or a tool depends on something outside the sandbox.")

    real = [r for r in out.runs if r.steps]
    if len(real) > 1 and len({r.status for r in real}) == 1:
        out.notes.append(f"All {len(real)} runs {real[0].status}. " + (
            "Faultline learns from failures, so give it harder tasks." if real[0].status == PASSED else
            "Rules and causes are found by comparing with runs that pass, so include some easier tasks."))
    if any(t.name in harness.irreversible for r in real for s in r.steps for t in s.results):
        out.notes.append("The agent used a tool that cannot be undone. Failures before that point cannot be proven, "
                         "unless the sandbox has a stand-in for the tool.")
    if real:
        # A replay repeats part of the run for free. On average about half of it is new.
        calls = replays * max(1.0, sum(len(r.steps) for r in real) / len(real) / 2)
        out.calls_per_failure = round(calls)
        steps = [s for r in real for s in r.steps]
        out.tokens_per_failure = round(calls * sum(s.tokens for s in steps) / len(steps))
        out.tokens_in_per_failure = round(calls * sum(s.tokens_in for s in steps) / len(steps))
    return out


@dataclass
class Comparison:
    before: list[Run]
    after: list[Run]

    @property
    def better(self) -> list[int]:
        return [i for i, (a, b) in enumerate(zip(self.before, self.after)) if b.passed and not a.passed]

    @property
    def worse(self) -> list[int]:
        return [i for i, (a, b) in enumerate(zip(self.before, self.after)) if a.passed and not b.passed]

    @property
    def p_value(self) -> float:
        """How likely a difference this large, either way, is by luck."""
        few, many = sorted((len(self.better), len(self.worse)))
        return min(1.0, 2 * sign_test(many, few))

    @property
    def verdict(self) -> str:
        if self.p_value > 0.05:
            return "No clear difference. Luck could explain it; more tasks may settle it."
        return "The new version is better." if len(self.better) > len(self.worse) else "The new version is worse."

    def to_dict(self, change: str = "", prices: dict | None = None) -> dict:
        """What a page needs to show it. ``change`` says in words what is new. ``prices`` are by model name."""
        def side(runs: list[Run]) -> dict:
            out = {"passed": sum(r.passed for r in runs), "total": len(runs), "likely": self.interval(runs),
                   "seconds": sum(r.seconds for r in runs) / max(1, len(runs)),
                   "tokens": sum(s.tokens + s.tokens_in for r in runs for s in r.steps) / max(1, len(runs))}
            price = (prices or {}).get(runs[0].model) if runs else None
            if price:
                out["cost"], out["currency"] = sum(r.cost(price) for r in runs) / len(runs), price[2]
            return out

        return {"change": change, "before": side(self.before), "after": side(self.after), "verdict": self.verdict,
                "p_value": self.p_value, "better": [self.after[i].id for i in self.better],
                "worse": [{"id": self.after[i].id, "reason": self.after[i].reason} for i in self.worse]}

    def interval(self, runs: list[Run]) -> tuple[float, float]:
        return wilson(sum(r.passed for r in runs), len(runs))


class Reworded:
    """A model whose first system message is replaced, to try another prompt without touching the agent."""

    def __init__(self, model, prompt: str):
        self.model, self.prompt = model, prompt
        self.name = f"{getattr(model, 'name', '')} with another prompt".strip()

    def __call__(self, messages, **options) -> dict:
        system = {"role": "system", "content": self.prompt}
        at = next((i for i, m in enumerate(messages) if m.get("role") == "system"), None)
        changed = [system, *messages] if at is None else [*messages[:at], system, *messages[at + 1:]]
        return self.model(changed, **options)


def compare(before: tuple[Harness, object], after: tuple[Harness, object], tasks: list, workers: int = 8, seed: int = 0,
            each: Callable[[Run], None] | None = None) -> Comparison:
    """Run two versions of an agent on the same tasks with the same seeds. Each version is (harness, model).

    ``each`` is called with every run as soon as it is finished, for example to save it.
    """
    def one(job) -> Run:
        (harness, model), task, number = job
        run = record(harness, task, model, seed=number)
        if each:
            each(run)
        return run

    with ThreadPoolExecutor(workers) as pool:
        jobs = [(version, task, seed + n) for version in (before, after) for n, task in enumerate(tasks)]
        runs = list(pool.map(one, jobs))
    return Comparison(runs[:len(tasks)], runs[len(tasks):])
