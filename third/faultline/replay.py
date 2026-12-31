"""Record an agent run, and run it again from any step.

The agent is an ordinary function ``agent(ctx, task)`` that asks for decisions
with ``ctx.llm(...)`` and acts with ``ctx.tool(...)``. To restart from step t we
call the same function in a fresh sandbox and hand it its own recorded
decisions for the first t model calls. The agent's code, its loop and its
memory therefore end up exactly where they were, with nothing to snapshot.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import inspect
import json
import platform
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable

from .clock import without_now
from .model import ModelError, about_model
from .trace import FAILED, PASSED, VERSION, Run, Step, ToolResult, canonical, mark, tool_calls


class ReplayDrift(RuntimeError):
    """The replayed run did not match the recording, so it proves nothing.

    ``then`` and ``now`` are the parts that should have been equal, if they are known.
    """

    def __init__(self, message: str, then: Any = None, now: Any = None):
        super().__init__(message)
        self.then, self.now = then, now


class BlockedTool(RuntimeError):
    """A replay tried to do something new that cannot be undone."""


class StepLimit(RuntimeError):
    pass


class CheckError(RuntimeError):
    """The success check itself broke, which says nothing about the agent."""


class _Stop(BaseException):
    """Ends a run from inside the agent. Not an Exception, so an agent's own error handling lets it pass."""


# --- no network in a replay, for agents that run inside this process

_replaying: contextvars.ContextVar["Context | None"] = contextvars.ContextVar("faultline_replaying", default=None)
_watching = False


def _watch(event: str, args: tuple) -> None:
    if event != "socket.connect" and event != "socket.sendto" and event != "socket.getaddrinfo":
        return
    ctx = _replaying.get()
    if ctx is None or sys._getframe(1).f_code.co_name.endswith("socketpair"):  # Windows makes pairs of sockets by connecting to itself
        return
    step = next((s for s in reversed(ctx.steps) if s is not None), None)
    tool = f"{step.results[-1].name} " if step and step.results else ""
    ctx.stopped = ctx.stopped or BlockedTool(
        f"the tool {tool}tried to use the network, which a replay does not allow, because it would do so again every time. "
        "Give the sandbox a stand-in for it, or set network=True on the Harness if it only reads")
    raise _Stop


def _no_network(ctx: "Context"):
    """Hold back connections of this run. It guards against mistakes, not against a tool that wants to get out."""
    global _watching
    if not _watching:
        _watching = True
        sys.addaudithook(_watch)
    return _replaying.set(ctx)


@contextlib.contextmanager
def offline(harness: "Harness"):
    """Hold back the network for tools that are tried out, as in a replay."""
    held = None if harness.network else _no_network(Context(harness, None, None))
    try:
        yield
    except _Stop:
        raise BlockedTool("a tool tried to use the network") from None
    finally:
        if held is not None:
            _replaying.reset(held)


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

    thread = threading.Thread(target=contextvars.copy_context().run, args=(work,))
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
    ignore                 patterns for text that may differ in a replay
    network                whether tools may use the network in a replay
    """

    world: Callable[[Any], Any]
    agent: Callable[["Context", Any], Any]
    call_tool: Callable[[Any, str, Any], str]
    check: Callable[[Any, Any, Any], tuple[bool, str]]
    irreversible: frozenset[str] = frozenset()
    name: str = "agent"
    max_steps: int = 60
    network: bool = False
    ignore: tuple[str, ...] = ()  # patterns for text that differs each time and means nothing, such as "in [0-9.]+s"
    sees_clock: bool = False  # it reads the time by itself, so two texts may differ in the moment they were made

    def about(self, world: Any) -> dict:
        """What a run should remember about the agent, so that a later change can be noticed."""
        try:
            return {"code": mark(open(inspect.getsourcefile(inspect.unwrap(self.agent)), encoding="utf-8", errors="replace").read())}
        except (TypeError, OSError):
            return {}

    def same(self, a: Any, b: Any) -> bool:
        """Whether two pieces of a run are equal, apart from what is to be ignored."""
        if a == b:
            return True
        return bool(self.ignore) and self.blur(a) == self.blur(b)

    def blur(self, value: Any) -> Any:
        if isinstance(value, str):
            for pattern in self.ignore:
                value = re.sub(pattern, "~", value)
            return value
        if isinstance(value, dict):
            return {k: self.blur(v) for k, v in value.items()}
        return [self.blur(v) for v in value] if isinstance(value, (list, tuple)) else value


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
    answered_by: list[str] = field(default_factory=list)  # the names the service gave itself, which can say more than the one asked for
    recorded_at: float = 0
    started: float = field(default_factory=time.time)
    stopped: Exception | None = None
    parallel: bool = False
    was_parallel: bool = False
    many_threads: bool = False  # the threads that ask say nothing about the agent, as when each request arrives on its own
    _lock: Any = field(default_factory=threading.RLock)
    _mine: Any = field(default_factory=threading.local)
    _caller: int | None = None
    _open: int = 0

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
        at = sum(s is not None for s in self.steps)
        with self._lock:
            known = None
            if self.was_parallel:  # only the order among readings of the same name can be relied on
                nth = sum(n == name for _, n, _ in self.values)
                known = next((v for i, v in enumerate(v for v in self.recorded_values if v[1] == name) if i == nth), None)
            elif len(self.values) < len(self.recorded_values):
                known = self.recorded_values[len(self.values)]
            if self.recorded and known and at <= self.keep and known[0] <= self.keep:
                if not self.was_parallel and known[:2] != [at, name]:
                    raise ReplayDrift(f"the agent read {name!r} where it read {known[1]!r} before")
                self.values.append([at, name, known[2]])
                return known[2]
        value = json.loads(json.dumps(_finish(read())))
        self.values.append([at, name, value])
        return value

    def _llm(self, messages: list[dict], tools: list[dict] | None = None, **params) -> dict:
        step = Step(messages=[_plain(m) for m in messages], response={}, tools=list(tools or []))
        with self._lock:
            # Calls from several threads, or overlapping ones, can come in another order next time.
            me = threading.get_ident()
            self.parallel |= self._open > 0 or self._caller not in (None, me) and not self.many_threads
            self._caller = me
            index = self._place(step)
            self._mine.step = step
            self._open += 1
        try:
            if step.replayed:
                response = self.recorded[index].response if index < self.keep else self.force
            else:
                started = time.monotonic()
                held = _replaying.set(None)  # the model itself may be reached
                seed = None if self.seed is None else self.seed * 1000 + index
                try:
                    response = self.model(step.messages, tools=tools, seed=seed, **params)
                finally:
                    _replaying.reset(held)
                step.ms = int((time.monotonic() - started) * 1000)
        finally:
            with self._lock:
                self._open -= 1
        if response.get("_by") and response["_by"] not in self.answered_by:
            self.answered_by.append(response["_by"])
        step.response = {k: v for k, v in response.items() if not k.startswith("_")}
        step.tokens, step.tokens_in = response.get("_tokens", 0), response.get("_tokens_in", 0)
        return dict(step.response)

    def _place(self, step: Step) -> int:
        """Give a request its position. One that belongs to the repeated part gets its recorded position."""
        if sum(s is not None for s in self.steps) >= self.harness.max_steps:
            raise StepLimit(f"stopped after {self.harness.max_steps} model calls")
        fixed = min(self.keep + 1, len(self.recorded))  # the step after the kept ones is where the branch starts
        if self.was_parallel:
            self.steps += [None] * (fixed - len(self.steps))
            for i in range(fixed):
                then = self.recorded[i]
                if self.steps[i] is None and self._repeats(step, then):
                    self.steps[i] = step
                    step.replayed = i < self.keep or self.force is not None
                    return i
            self.steps.append(step)  # new work; a repeated step that never comes is noticed at the end
            return len(self.steps) - 1
        index = len(self.steps)
        self._check_results(index - 1)
        if index < self.keep or (index == self.keep and self.force is not None):
            then = self.recorded[index]
            if not self._repeats(step, then):
                raise ReplayDrift(f"the agent asked something different at step {index + 1}", then.messages, step.messages)
            step.replayed = True
        self.steps.append(step)
        return index

    def _repeats(self, step: Step, then: Step) -> bool:
        return self._same(step.messages, then.messages) and self.harness.same(step.tools, then.tools)

    def _same(self, now: Any, then: Any) -> bool:
        if self.harness.same(now, then):
            return True
        if not self.harness.sees_clock:
            return False
        waited = sum(s.ms for s in self.recorded) / 1000 + 3600  # when a recording ended is known only roughly: tools take time too
        return self.harness.same(without_now(now, self.started - 60, time.time() + 60),
                                 without_now(then, self.recorded_at - 60, self.recorded_at + waited))

    def _owner(self, name: str, args: Any) -> tuple[Step, int]:
        """The step whose decision a tool call carries out."""
        made = [s for s in self.steps if s is not None]
        if not made:
            raise RuntimeError("a tool was called before the first model call")
        step = made[-1]
        if self.parallel or self.was_parallel:
            def waiting(s: Step) -> bool:
                asked = [(n, canonical(a)) for n, a in tool_calls(s.response)]
                return asked.count((name, canonical(args))) > sum(
                    (t.name, canonical(t.args)) == (name, canonical(args)) for t in s.results)

            mine = getattr(self._mine, "step", None)
            step = mine if mine and waiting(mine) else next((s for s in made if waiting(s)), mine or step)
        return step, next(i for i, s in enumerate(self.steps) if s is step)

    def _tool(self, name: str, args: Any) -> str:
        with self._lock:
            step, index = self._owner(name, args)
            position = len(step.results)
            if name in self.harness.irreversible and self.recorded:
                known = self.recorded[index].results if index < self.keep else []
                if position < len(known) and known[position].name == name \
                        and canonical(known[position].args) == canonical(args):
                    step.results.append(known[position])
                    return known[position].result
                raise BlockedTool(f"{name} cannot be undone, so a replay will not call it")
            entry = ToolResult(name, args, "")
            step.results.append(entry)
        try:
            entry.result = str(_finish(self.harness.call_tool(self.world, name, args)))
        except Exception as err:  # the agent sees tool failures; they do not end the run
            entry.result, entry.error = f"Error: {err}", True
        return entry.result

    def _check_results(self, index: int) -> None:
        """A kept step must produce the same tool results it did when recorded."""
        if 0 <= index < self.keep:
            now, then = self.steps[index].results, self.recorded[index].results
            now, then = ([[r.name, canonical(r.args), r.result] for r in results] for results in (now, then))
            if not self._same(now, then):
                raise ReplayDrift(f"the tools answered differently at step {index + 1}", then, now)

    def _close(self) -> None:
        """Last check of the repeated part, once the agent is done."""
        if self.was_parallel:
            for i in range(self.keep):
                if i >= len(self.steps) or self.steps[i] is None:
                    raise ReplayDrift(f"the agent did not repeat step {i + 1}")
                self._check_results(i)
            if self.force is not None and (len(self.steps) <= self.keep or self.steps[self.keep] is None):
                raise ReplayDrift(f"the agent did not reach step {self.keep + 1} again")
        elif self.steps:
            self._check_results(len(self.steps) - 1)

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
    ctx = Context(harness, None, model, **options)
    held = None if harness.network or not ctx.recorded else _no_network(ctx)
    try:
        return _carry_out(ctx, harness, task, model)
    except _Stop:  # outside the agent itself, as in its check
        raise ctx.stopped from None
    finally:
        if held is not None:
            _replaying.reset(held)


def _carry_out(ctx: Context, harness: Harness, task: Any, model) -> Run:
    world = ctx.world = harness.world(task)
    run = Run(task=task, agent=harness.name, model=getattr(model, "name", ""),
              made={"seed": ctx.seed, "faultline": VERSION, "python": platform.python_version(), "system": f"{platform.system()} {platform.machine()}",
                    **about_model(model), **harness.about(world)})
    try:
        run.output = _finish(harness.agent(ctx, task))
    except _Stop:
        pass
    except CheckError:
        raise
    except Exception as err:
        run.status, run.reason = FAILED, f"the agent crashed: {type(err).__name__}: {err}"
    if ctx.was_parallel and not ctx.stopped:
        ctx._close()
    if ctx.answered_by:
        run.made["answered_by"] = sorted(ctx.answered_by)
    run.steps, run.values = [s for s in ctx.steps if s is not None], ctx.values
    run.parallel = ctx.parallel or ctx.was_parallel
    if ctx.stopped:  # looked at even if the agent carried on: what came after means nothing
        if not isinstance(ctx.stopped, StepLimit):
            raise ctx.stopped
        run.status, run.reason = FAILED, str(ctx.stopped)
    if run.status == FAILED:
        return run
    if not ctx.was_parallel:
        ctx._close()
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
                      recorded_values=run.values, was_parallel=run.parallel, recorded_at=run.created)
    branch.source = f"replay:{run.id}:{keep}"
    return branch
