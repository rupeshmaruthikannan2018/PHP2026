"""Agents and set-ups that used to be recorded wrongly or could not be replayed."""
import asyncio
import itertools
import json
import random
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace

import pytest

from faultline import ModelError, Rule, Store, diagnose, record, replay
from faultline.replay import BlockedTool, CheckError, ReplayDrift
from faultline.diagnose import model_helper
from faultline.rules import Facts, prove
from faultline.server import run_view
from tests.toy import TOOL, Walker, agent, harness, move


def careless(ctx, task):
    """Carries on whatever goes wrong, as many real agents do."""
    messages = [{"role": "user", "content": "walk"}]
    for _ in range(task["length"]):
        try:
            reply = ctx.llm(messages, tools=[TOOL])
            messages.append(reply)
            args = json.loads(reply["tool_calls"][0]["function"]["arguments"])
            messages.append({"role": "tool", "tool_call_id": "x", "content": ctx.tool("move", args)})
        except Exception:
            continue
    return "arrived"


def test_an_outage_is_never_recorded_as_a_result():
    def down(*_, **__):
        raise ModelError("offline")

    with pytest.raises(ModelError):
        record(replace(harness, agent=careless), {"length": 3}, down)


def test_an_agent_cannot_swallow_drift_or_a_blocked_tool():
    noise = replace(harness, agent=careless, call_tool=lambda *_: str(random.random()))
    run = record(noise, {"length": 4}, Walker())
    with pytest.raises(ReplayDrift):
        replay(noise, run, Walker(), 3)
    live = replace(harness, agent=careless, irreversible=frozenset({"move"}))
    with pytest.raises(BlockedTool):
        replay(live, record(live, {"length": 4}, Walker()), Walker(), 2)


def test_an_agent_that_ignores_errors_still_stops_at_the_step_limit():
    def forever(ctx, task):
        while True:
            try:
                ctx.llm([{"role": "user", "content": "walk"}])
            except Exception:
                pass

    run = record(replace(harness, agent=forever, max_steps=5), {}, Walker())
    assert (run.status, len(run.steps)) == ("failed", 5)


def test_async_agents_tools_and_checks():
    async def walk(ctx, task):
        await asyncio.sleep(0)
        return agent(ctx, task)

    async def move(world, name, args):
        await asyncio.sleep(0)
        return harness.call_tool(world, name, args)

    async def check(*args):
        return harness.check(*args)

    slow = replace(harness, agent=walk, call_tool=move, check=check)
    run = record(slow, {"length": 6}, Walker(at={3: 1.0}))
    assert run.status == "failed" and len(run.steps) == 6 and run.steps[0].results[0].result == "moved right"
    assert diagnose(slow, run, Walker(0.05, {3: 0.5})).step == 3

    async def inside_a_loop():
        return record(slow, {"length": 2}, Walker())

    assert asyncio.run(inside_a_loop()).passed


def test_a_broken_check_is_not_blamed_on_the_agent():
    with pytest.raises(CheckError):
        record(replace(harness, check=lambda *_: 1 / 0), {"length": 1}, Walker())
    run = record(harness, {"length": 3}, Walker(at={1: 1.0}))
    result = diagnose(replace(harness, check=lambda *_: 1 / 0), run, Walker())
    assert result.verdict == "not_replayable" and "check crashed" in result.detail


def test_values_from_outside_are_replayed(tmp_path):
    clock = itertools.count()

    def timed(ctx, task):
        messages = [{"role": "user", "content": f"start {ctx.value('now', lambda: next(clock))}"}]
        for _ in range(task["length"]):
            reply = ctx.llm(messages, tools=[TOOL])
            args = json.loads(reply["tool_calls"][0]["function"]["arguments"])
            messages += [reply, {"role": "tool", "tool_call_id": "x",
                                 "content": f"{ctx.tool('move', args)} at {ctx.value('now', lambda: next(clock))}"}]

    ticking = replace(harness, agent=timed)
    store = Store(tmp_path / "x.db")
    run = record(ticking, {"length": 6}, Walker(at={3: 1.0}))
    store.add(run)
    run = store.get(run.id)
    assert [v[2] for v in run.values] == list(range(7))
    branch = replay(ticking, run, Walker(), 3)
    assert [v[2] for v in branch.values[:4]] == [0, 1, 2, 3] and branch.values[4][2] > 6
    assert diagnose(ticking, run, Walker(0.05, {3: 0.5})).step == 3


def test_a_database_from_an_older_version_still_opens(tmp_path):
    path = tmp_path / "old.db"
    run = record(harness, {"length": 2}, Walker())
    store = Store(path)
    store.add(run)
    store.close()
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE runs DROP COLUMN outside")
    db.commit()
    db.close()
    assert Store(path).get(run.id).values == []


def test_openai_style_agents_may_append_the_reply_object():
    def chat(ctx, task):
        messages = [{"role": "user", "content": "walk"}]
        for _ in range(task["length"]):
            reply = ctx.openai.chat.completions.create(model="any", messages=messages, tools=[TOOL]).choices[0].message
            messages.append(reply)
            for call in reply.tool_calls:
                messages.append({"role": "tool", "tool_call_id": call.id,
                                 "content": ctx.tool(call.function.name, json.loads(call.function.arguments))})

    old = replace(harness, agent=chat)
    run = record(old, {"length": 6}, Walker(at={3: 1.0}))
    assert run.reason == "wrong turn at [3]"
    assert diagnose(old, run, Walker(0.05, {3: 0.5})).step == 3


def test_a_rule_is_not_accepted_when_its_runs_cannot_be_replayed():
    live = replace(harness, irreversible=frozenset({"move"}))
    runs = [record(harness, {"length": 6}, Walker(at={3: 1.0})) for _ in range(5)]
    proof, = prove(live, Walker(), [{"rule": Rule("no_repeat", "move"), "hits": 5}], runs)
    assert not proof.accepted and proof.unseen == 5 and "could not be replayed" in proof.reason


def test_pictures_and_empty_replies(tmp_path):
    parts = [{"type": "text", "text": "walk"}, {"type": "image_url", "image_url": {"url": "data:x"}}]

    def looking(ctx, task):
        return agent(SimpleNamespace(llm=lambda m, tools: ctx.llm([{"role": "user", "content": parts}, *m[1:]], tools=tools),
                                     tool=ctx.tool), task)

    eyes = replace(harness, agent=looking)
    run = record(eyes, {"length": 6}, Walker(at={3: 1.0}))
    assert diagnose(eyes, run, Walker(0.05, {3: 0.5}), helper=model_helper(Walker())).step == 3
    assert Facts.read(run.steps[-1].messages).request == "walk\n[image_url]\n"
    assert model_helper(Walker())(run, 3)[0]["tool_calls"]
    store = Store(tmp_path / "x.db")
    store.add(run)
    assert run_view(store, run.id)["steps"][0]["added"] == [{"role": "user", "content": "walk\n[image_url]"}]

    talk = replace(harness, agent=lambda ctx, task: ctx.llm([{"role": "user", "content": "hi"}]).get("content"),
                   check=lambda *_: (False, "no"))
    for content in (None, parts):
        def mute(*_, **__):
            return {"role": "assistant", "content": content}
        assert diagnose(talk, record(talk, {}, mute), mute).verdict == "beyond_agent"


def test_text_cut_inside_an_emoji_can_be_saved(tmp_path):
    store = Store(tmp_path / "x.db")
    run = replace(record(harness, {"length": 1, "note": "\ud83d"}, Walker()), reason="\ud83d")
    store.add(run)
    assert store.get(run.id).task == run.task


def test_a_task_that_cannot_be_saved_is_refused_before_the_run():
    with pytest.raises(TypeError, match="plain JSON"):
        record(harness, {"length": 1, "when": object()}, None)


def team(ctx, task):
    """Two workers think at the same time, each with its own tools, and a third call sums up."""
    def work(name):
        messages = [{"role": "user", "content": f"walk as {name}"}]
        for _ in range(3):
            reply = ctx.llm(messages, tools=[TOOL])
            args = json.loads(reply["tool_calls"][0]["function"]["arguments"])
            messages += [reply, {"role": "tool", "tool_call_id": "x", "content": ctx.tool("move", args)}]
        return messages[-1]["content"]

    with ThreadPoolExecutor(2) as pool:
        both = list(pool.map(work, ["ann", "bob"]))
    return ctx.llm([{"role": "user", "content": f"sum up {both}"}])


class SlowPair:
    """Answers after a random wait, so the calls keep changing places. Bob goes wrong at his second step."""

    def __init__(self, slip):
        self.slip = slip

    def __call__(self, messages, tools=None, seed=None, **_):
        time.sleep(random.random() * 0.004)
        who, step = messages[0]["content"], sum(m["role"] == "assistant" for m in messages)
        wrong = "bob" in who and "sum" not in who and step == 1 and random.Random(f"{seed}").random() < self.slip
        return move("wrong" if wrong else "right", step)


def test_agents_that_think_in_parallel_can_be_replayed_and_diagnosed(tmp_path):
    def check(world, task, output):
        return "wrong" not in world.moves, "wrong turn" if "wrong" in world.moves else "ok"

    pair = replace(harness, agent=team, check=check)
    store = Store(tmp_path / "x.db")
    for _ in range(5):
        run = record(pair, {}, SlowPair(1.0))
        store.add(run)
        run = store.get(run.id)
        assert run.parallel and len(run.steps) == 7 and not run.passed
        for step in run.steps[:6]:  # every tool call belongs to the decision that asked for it
            asked = json.loads(step.response["tool_calls"][0]["function"]["arguments"])
            assert [r.args for r in step.results] == [asked]
        truth = next(i for i, s in enumerate(run.steps) if "wrong" in json.dumps(s.response))
        result = diagnose(pair, run, SlowPair(0.5))
        assert (result.verdict, result.step) == ("confirmed", truth), result.detail


def test_drift_is_still_noticed_in_a_parallel_agent():
    noise = replace(harness, agent=team, call_tool=lambda *_: str(random.random()), check=lambda *_: (False, "no"))
    run = record(noise, {}, SlowPair(0))
    with pytest.raises(ReplayDrift):
        replay(noise, run, SlowPair(0), 7)
