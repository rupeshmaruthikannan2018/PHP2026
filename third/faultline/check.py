"""Before spending anything: can this agent be replayed? And after a change: did it help?"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from .program import Program
from .replay import BlockedTool, CheckError, Harness, ReplayDrift, record, replay
from .rules import _state, sign_test
from .stats import wilson
from .store import title
from .trace import PASSED, Run, canonical, mark


def difference(then: Any, now: Any) -> str:
    """The first place where two recordings of the same step differ, in words."""
    a, b = canonical(then), canonical(now)
    at = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), None)
    return "" if at is None else f" First difference: ...{a[max(0, at - 30):at + 40]}... became ...{b[max(0, at - 30):at + 40]}..."


def changing(then: Any, now: Any) -> str | None:
    """A pattern for the text that changed between two recordings of the same step, if only numbers changed."""
    if isinstance(then, str) and isinstance(now, str):
        if then == now:
            return None
        for a, b in zip(then.splitlines(), now.splitlines()):
            if a != b and re.sub(r"\d+", "0", a) == re.sub(r"\d+", "0", b):
                start = next(i for i, (x, y) in enumerate(zip(a, b)) if x != y)
                end = next(i for i, (x, y) in enumerate(zip(a[::-1], b[::-1])) if x != y)
                left = re.search(r"(?:\S+\s)?\S*$", a[:start])[0]
                right = re.match(r"\S*(?:\s\S+)?", a[len(a) - end:])[0]
                return re.sub(r"\d+", lambda _: r"\d+", re.escape(left + a[start:len(a) - end] + right)).replace("\\ ", " ").replace("\\-", "-")
        return None
    if isinstance(then, dict) and isinstance(now, dict):
        then, now = list(then.values()), list(now.values())
    if isinstance(then, list) and isinstance(now, list):
        return next((p for a, b in zip(then, now) if (p := changing(a, b))), None)
    return None


@dataclass
class Setup:
    problems: list[str] = field(default_factory=list)  # these stop Faultline from proving anything
    ignore: list[str] = field(default_factory=list)  # patterns that would let the runs be repeated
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
    out, program = Setup(), isinstance(harness, Program)

    def problem(text: str) -> None:
        if text not in out.problems:
            out.problems.append(text)

    if program and not harness.isolated:
        out.notes.append("Isolation is off: whatever this program does to files, databases and services elsewhere, every replay does again.")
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
        except CheckError as err:
            problem(str(err))
            break
        try:
            run = record(harness, task, model, seed=number)
        except CheckError as err:
            problem(str(err) if program else f"{err}. Make check() cope with everything an agent may leave behind.")
            continue
        out.runs.append(run)
        if program and harness.isolated and number == 0 and (links := harness.world(task).leaving()):
            out.notes.append(f"Links in the folder lead out of it ({', '.join(list(links)[:3])}). What they lead to can be read, but not changed.")
        if not run.steps:
            problem(f"The program never asked a model at the address it was given. Make it read OPENAI_BASE_URL or ANTHROPIC_BASE_URL, "
                    f"or pass it the address with {{url}}. {run.reason or 'It printed: ' + str(run.output)[:200]}" if program else
                    "The agent never called ctx.llm(...), so there is nothing to replay. Use ctx.llm instead of your own model client.")
            continue
        if "the agent crashed" in run.reason:
            out.notes.append(f"Run {number + 1} ended because {run.reason}" + (
                ". If it lacks something from outside its folder: files are named under \"readable\", variables under \"pass_env\", "
                "and a stand-in for a service under \"service\"." if program and harness.isolated else ""))
        try:
            again = [replay(harness, run, model, len(run.steps)) for _ in range(2)]
        except ReplayDrift as err:
            pattern = program and changing(err.then, err.now)
            if pattern:
                if pattern not in out.ignore:
                    out.ignore.append(pattern)
                continue
            if program:
                problem(f"Repeating a run gave something else: {err}. Something the program does depends on more than its folder and the "
                        f"model, such as the time, a random number or live data.{difference(err.then, err.now)}")
                continue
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

    if out.ignore:
        known = [*harness.ignore, *out.ignore]
        problem("Some numbers change from run to run and stop a replay. If they mean nothing, leave them out of the comparison: "
                f'add  "ignore": {json.dumps(known)}  to faultline.json.')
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
    def difference(self) -> tuple[float, float, float]:
        """How much the pass rate changed, and between which values the true change likely lies."""
        n, up, down = len(self.before), len(self.better), len(self.worse)
        if not n:
            return 0.0, -1.0, 1.0
        more, b, c = n + 2, up + 0.5, down + 0.5  # Agresti and Min's interval for pairs, which holds for few of them
        middle, spread = (b - c) / more, 1.96 * ((b + c) - (b - c) ** 2 / more) ** 0.5 / more
        return (up - down) / n, max(-1.0, middle - spread), min(1.0, middle + spread)

    @property
    def verdict(self) -> str:
        if self.p_value > 0.05:
            return "No clear difference. Luck could explain it; more tasks may settle it."
        return "The new version is better." if len(self.better) > len(self.worse) else "The new version is worse."

    def to_dict(self, change: str = "", prices: dict | None = None, scenario: Callable[[Any], str] | None = None) -> dict:
        """What a page needs to show it. ``change`` says in words what is new. ``prices`` are by model name.
        ``scenario`` names the kind of a task, to see where a change helps and where it does not."""
        def side(runs: list[Run]) -> dict:
            out = {"passed": sum(r.passed for r in runs), "total": len(runs), "likely": self.interval(runs),
                   "seconds": sum(r.seconds for r in runs) / max(1, len(runs)),
                   "tokens": sum(s.tokens + s.tokens_in for r in runs for s in r.steps) / max(1, len(runs))}
            price = (prices or {}).get(runs[0].model) if runs else None
            if price:
                out["cost"], out["currency"] = sum(r.cost(price) for r in runs) / len(runs), price[2]
            return out

        pairs = [{"title": title(a.task), "scenario": scenario(a.task) if scenario else None,
                  **{name: {"id": r.id, "passed": r.passed, "reason": r.reason, "steps": len(r.steps), "seconds": r.seconds,
                            "tokens": sum(s.tokens + s.tokens_in for s in r.steps)} for name, r in (("before", a), ("after", b))}}
                 for a, b in zip(self.before, self.after)]
        return {"change": change, "pairs": pairs, "difference": self.difference, "before": side(self.before), "after": side(self.after), "verdict": self.verdict,
                "p_value": self.p_value, "better": [self.after[i].id for i in self.better],
                "worse": [{"id": self.after[i].id, "reason": self.after[i].reason} for i in self.worse]}

    def interval(self, runs: list[Run]) -> tuple[float, float]:
        return wilson(sum(r.passed for r in runs), len(runs))


class Reworded:
    """A model whose first system message is replaced, to try another prompt without touching the agent."""

    def __init__(self, model, prompt: str):
        self.model, self.prompt = model, prompt
        self.name = f"{getattr(model, 'name', '')} with another prompt".strip()

    def about(self) -> dict:
        return {"prompt": mark(self.prompt)}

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
