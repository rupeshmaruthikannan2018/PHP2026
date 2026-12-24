"""Record an agent run, and run it again from any step.

The agent is an ordinary function ``agent(ctx, task)`` that asks for decisions
with ``ctx.llm(...)`` and acts with ``ctx.tool(...)``. To restart from step t we
call the same function in a fresh sandbox and hand it its own recorded
decisions for the first t model calls. The agent's code, its loop and its
memory therefore end up exactly where they were, with nothing to snapshot.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import threading
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable

from .model import ModelError
from .trace import ERROR, FAILED, PASSED, Run, Step, ToolResult, canonical


class ReplayDrift(RuntimeError):
    """The replayed run did not match the recording, so it proves nothing."""


class BlockedTool(RuntimeError):
    """A replay tried to do something new that cannot be undone."""


class StepLimit(RuntimeError):
    pass


class CheckError(RuntimeError):
    """The success check itself broke, which says nothing about the agent."""


class _Stop(BaseException):
    """Ends a run from inside the agent. Not an Exception, so an agent's own error handling lets it pass."""


def _finish(value):
    """The result of ``value``, waiting for it if it came from an async function."""
    if not inspect.isawaitable(value):
        return value

    async def wait():
        return await value

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(wait())
    box: list = []  # already inside an event loop, which cannot be entered twice

    def work():
        try:
            box.append((asyncio.run(wait()), None))
        except BaseException as err:
            box.append((None, err))

    thread = threading.Thread(target=work)
    thread.start()
    thread.join()
    if box[0][1]:
        raise box[0][1]
    return box[0][0]


class Message(SimpleNamespace):
    """A reply shaped like the OpenAI client's, which agents often append to their messages as it is."""

    def model_dump(self, **_) -> dict:
        calls = [{"id": c.id, "type": c.type, "function": dict(vars(c.function))} for c in self.tool_calls or []]
        return {"role": self.role, "content": self.content or "", **({"tool_calls": calls} if calls else {})}


def _plain(message) -> dict:
    return message.model_dump(exclude_none=True) if hasattr(message, "model_dump") else dict(message)


@dataclass
class Harness:
    """How to run one agent on one task and decide whether it succeeded.

    world(task)            a fresh, isolated sandbox for the tools
    agent(ctx, task)       the agent; its return value is the output
    call_tool(world, name, args)   carry out one tool call, return text
    check(world, task, output)     (passed, reason)
    irreversible           tools that must never run again for real: a replay
                           answers them from the recording, or stops
    """

    world: Callable[[Any], Any]
    agent: Callable[["Context", Any], Any]
    call_tool: Callable[[Any, str, Any], str]
    check: Callable[[Any, Any, Any], tuple[bool, str]]
    irreversible: frozenset[str] = frozenset()
    name: str = "agent"
    max_steps: int = 60


@dataclass
class Context:
    harness: Harness
    world: Any
    model: Callable[..., dict]
    seed: int | None = None
    recorded: list[Step] = field(default_factory=list)
    keep: int = 0
    force: dict | None = None
    steps: list[Step] = field(default_factory=list)
    values: list = field(default_factory=list)
    recorded_values: list = field(default_factory=list)
    stopped: Exception | None = None

    def llm(self, messages: list[dict], tools: list[dict] | None = None, **params) -> dict:
        return self._guard(self._llm, messages, tools, **params)

    def tool(self, name: str, args: Any) -> str:
        return self._guard(self._tool, name, args)

    def value(self, name: str, read: Callable[[], Any]) -> Any:
        """Something from outside that changes between runs, such as the time or a random number.

        It is recorded, and a replay gets the recorded value back:
        ``now = ctx.value("now", time.time)``. The value must fit in JSON.
        """
        return self._guard(self._value, name, read)

    def _guard(self, work, *args, **kwargs):
        if self.stopped:
            raise _Stop
        try:
            return work(*args, **kwargs)
        except (ModelError, ReplayDrift, BlockedTool, StepLimit) as err:
            self.stopped = err
            raise _Stop from err

    def _value(self, name: str, read: Callable[[], Any]) -> Any:
        position, at = len(self.values), len(self.steps)
        if self.recorded and at <= self.keep and position < len(self.recorded_values) \
                and self.recorded_values[position][0] <= self.keep:
            step, known, value = self.recorded_values[position]
            if (step, known) != (at, name):
                raise ReplayDrift(f"the agent read {name!r} where it read {known!r} before")
        else:
            value = json.loads(json.dumps(_finish(read())))
        self.values.append([at, name, value])
        return value

    def _llm(self, messages: list[dict], tools: list[dict] | None = None, **params) -> dict:
        messages = [_plain(m) for m in messages]
        index = len(self.steps)
        if index >= self.harness.max_steps:
            raise StepLimit(f"stopped after {self.harness.max_steps} model calls")
        self._check_results(index - 1)
        step = Step(messages=[dict(m) for m in messages], response={}, tools=list(tools or []))
        scripted = index < self.keep or (index == self.keep and self.force is not None)
        if scripted:
            then = self.recorded[index]
            if step.messages != then.messages or step.tools != then.tools:
                raise ReplayDrift(f"the agent asked something different at step {index + 1}")
            response = self.recorded[index].response if index < self.keep else self.force
            step.replayed = True
        else:
            started = time.monotonic()
            seed = None if self.seed is None else self.seed * 1000 + index
            response = self.model(messages, tools=tools, seed=seed, **params)
            step.ms = int((time.monotonic() - started) * 1000)
        step.response = {k: v for k, v in response.items() if k != "_tokens"}
        step.tokens = response.get("_tokens", 0)
        self.steps.append(step)
        return dict(step.response)

    def _tool(self, name: str, args: Any) -> str:
        if not self.steps:
            raise RuntimeError("a tool was called before the first model call")
        step, index = self.steps[-1], len(self.steps) - 1
        position = len(step.results)
        if name in self.harness.irreversible and self.recorded:
            known = self.recorded[index].results if index < self.keep else []
            if position < len(known) and known[position].name == name \
                    and canonical(known[position].args) == canonical(args):
                step.results.append(known[position])
                return known[position].result
            raise BlockedTool(f"{name} cannot be undone, so a replay will not call it")
        error = False
        try:
            result = str(_finish(self.harness.call_tool(self.world, name, args)))
        except Exception as err:  # the agent sees tool failures; they do not end the run
            result, error = f"Error: {err}", True
        step.results.append(ToolResult(name, args, result, error))
        return result

    def _check_results(self, index: int) -> None:
        """A kept step must produce the same tool results it did when recorded."""
        if 0 <= index < self.keep:
            now, then = self.steps[index].results, self.recorded[index].results
            if [(r.name, canonical(r.args), r.result) for r in now] != \
               [(r.name, canonical(r.args), r.result) for r in then]:
                raise ReplayDrift(f"the tools answered differently at step {index + 1}")

    @property
    def openai(self):
        """Stand-in for an OpenAI client, for agents already written against one."""

        def create(messages, tools=None, model=None, **params):
            if params.pop("stream", False):
                raise ValueError("streaming is not supported here; call without stream=True")
            reply = self.llm(messages, tools=tools, **params)
            calls = [
                SimpleNamespace(id=c["id"], type="function",
                                function=SimpleNamespace(**c["function"]))
                for c in reply.get("tool_calls") or []
            ]
            message = Message(role="assistant", content=reply.get("content"),
                              tool_calls=calls or None)
            return SimpleNamespace(choices=[SimpleNamespace(
                index=0, message=message, finish_reason="tool_calls" if calls else "stop")])

        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def _execute(harness: Harness, task: Any, model, **options) -> Run:
    world = harness.world(task)
    ctx = Context(harness, world, model, **options)
    run = Run(task=task, agent=harness.name, model=getattr(model, "name", ""))
    run.steps, run.values = ctx.steps, ctx.values
    try:
        run.output = _finish(harness.agent(ctx, task))
    except _Stop:
        pass
    except Exception as err:
        run.status, run.reason = FAILED, f"the agent crashed: {type(err).__name__}: {err}"
    if ctx.stopped:  # looked at even if the agent carried on: what came after means nothing
        if not isinstance(ctx.stopped, StepLimit):
            raise ctx.stopped
        run.status, run.reason = FAILED, str(ctx.stopped)
    if run.status == FAILED:
        return run
    ctx._check_results(len(ctx.steps) - 1)
    try:
        ok, reason = _finish(harness.check(world, task, run.output))
    except Exception as err:
        raise CheckError(f"the success check crashed: {type(err).__name__}: {err}") from err
    run.status, run.reason = (PASSED if ok else FAILED), reason
    return run


def record(harness: Harness, task: Any, model, seed: int | None = None) -> Run:
    try:
        json.dumps(task)  # found out now, and not after the run has been paid for
    except (TypeError, ValueError) as err:
        raise TypeError(f"the task must be plain JSON data, or it could not be replayed later: {err}") from None
    return _execute(harness, task, model, seed=seed)


def replay(harness: Harness, run: Run, model, keep: int, force: dict | None = None,
           seed: int | None = None) -> Run:
    """Repeat ``run`` with its first ``keep`` decisions fixed, then let the agent continue.

    ``force`` replaces the next decision. Raises ReplayDrift if the repeated
    part does not match the recording.
    """
    if not 0 <= keep <= len(run.steps):
        raise ValueError(f"keep must be between 0 and {len(run.steps)}")
    if force is not None and keep == len(run.steps):
        raise ValueError("there is no step left to replace")
    branch = _execute(harness, run.task, model, seed=seed, recorded=run.steps, keep=keep, force=force,
                      recorded_values=run.values)
    branch.source = f"replay:{run.id}:{keep}"
    return branch
