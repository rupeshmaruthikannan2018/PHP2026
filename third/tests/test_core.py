import json
import random
from dataclasses import replace as copy

import pytest

from faultline import (BlockedTool, Harness, ModelError, ReplayDrift, Settings, Store, diagnose, record,
                       replay, try_fix)
from faultline.diagnose import BEYOND, BUDGET, CONFIRMED, NOT_REPLAYABLE, UNSTABLE, UNCONFIRMED, Proof
from faultline.lessons import make_lesson, run_lesson, to_jsonl, training_rows, write_tests
from faultline.stats import fisher_greater, wilson
from faultline.trace import Run, Step, action_key

from .toy import Walker, harness, move


def broken_run(length=8, step=4):
    """A run with exactly one wrong turn, at ``step``."""
    run = record(harness, {"length": length}, Walker(at={step: 1.0}))
    assert not run.passed
    return run


# --- record and replay

def test_replay_repeats_the_recording_without_the_model():
    run = broken_run()

    def forbidden(*a, **k):
        raise AssertionError("the model must not be called")

    again = replay(harness, run, forbidden, keep=len(run.steps))
    assert (again.status, again.reason) == (run.status, run.reason)


def test_replacing_the_wrong_step_fixes_the_run_and_replacing_another_does_not():
    run = broken_run()
    assert replay(harness, run, Walker(), 4, force=move("right", 4)).passed
    assert not replay(harness, run, Walker(), 5, force=move("right", 5)).passed


def test_a_changed_agent_is_reported_not_trusted():
    run = broken_run()

    def other(ctx, task):
        ctx.llm([{"role": "user", "content": "something new"}])

    with pytest.raises(ReplayDrift):
        replay(copy(harness, agent=other), run, Walker(), 3)


def test_tools_that_answer_differently_are_reported():
    run = broken_run()
    noisy = copy(harness, call_tool=lambda w, n, a: f"moved {random.random()}")
    with pytest.raises(ReplayDrift):
        replay(noisy, run, Walker(), 3)
    # also when the whole run is kept, where no later model call would notice
    with pytest.raises(ReplayDrift):
        replay(noisy, broken_run(length=1, step=0), Walker(), 1)


def test_irreversible_tools_never_run_again():
    calls = []

    def call_tool(world, name, args):
        calls.append(args)
        return harness.call_tool(world, name, args)

    live = copy(harness, call_tool=call_tool, irreversible=frozenset({"move"}))
    run = record(live, {"length": 4}, Walker(at={2: 1.0}))
    assert len(calls) == 4
    replay_steps = replay(live, run, Walker(), 4).steps
    assert len(replay_steps) == 4 and len(calls) == 4
    with pytest.raises(BlockedTool):
        replay(live, run, Walker(), 2)
    assert len(calls) == 4
    assert diagnose(live, run, Walker()).verdict == NOT_REPLAYABLE


def test_an_agent_crash_is_a_failure_but_a_model_outage_is_not():
    def crash(ctx, task):
        ctx.llm([])
        raise KeyError("x")

    assert "KeyError" in record(copy(harness, agent=crash), {}, Walker()).reason

    def down(*a, **k):
        raise ModelError("offline")

    with pytest.raises(ModelError):
        record(harness, {"length": 2}, down)


def test_openai_style_agents_work():
    def agent(ctx, task):
        reply = ctx.openai.chat.completions.create(model="any", messages=[{"role": "user", "content": "go"}])
        call = reply.choices[0].message.tool_calls[0]
        ctx.tool(call.function.name, json.loads(call.function.arguments))

    assert record(copy(harness, agent=agent), {}, Walker()).passed


# --- diagnosis

@pytest.mark.parametrize("length,step", [(1, 0), (6, 0), (6, 3), (6, 5), (40, 0), (40, 23), (40, 39)])
def test_finds_the_planted_step(length, step):
    d = diagnose(harness, broken_run(length, step), Walker(slip=0.01))
    assert (d.verdict, d.step) == (CONFIRMED, step)
    assert action_key(d.proof.fix) == action_key(move("right", 0))


def test_long_runs_need_few_replays():
    d = diagnose(harness, broken_run(150, 111), Walker(), Settings())
    assert (d.verdict, d.step) == (CONFIRMED, 111)
    assert d.replays < 250


def test_an_agent_that_cannot_do_it_is_not_blamed_on_a_step():
    run = record(harness, {"length": 5}, Walker(at={2: 1.0}))
    assert diagnose(harness, run, Walker(at={2: 1.0})).verdict == BEYOND


def test_a_helper_finds_what_the_agent_never_tries():
    run = record(harness, {"length": 5}, Walker(at={2: 1.0}))
    d = diagnose(harness, run, Walker(at={2: 1.0}), helper=lambda run, step: [move("right", step)])
    assert (d.verdict, d.step, d.proof.found_by) == (CONFIRMED, 2, "helper")


def test_two_separate_mistakes_are_not_pinned_on_one():
    run = record(harness, {"length": 8}, Walker(at={2: 1.0, 6: 1.0}))
    d = diagnose(harness, run, Walker())
    # Only the last mistake can be undone alone while both are kept before it;
    # restarting before the first repairs both, so replacing step 2 alone works too.
    assert d.verdict == CONFIRMED and d.step in (2, 6)
    assert d.proof.kept_passes <= d.proof.kept_runs - 4


def test_unstable_checks_are_refused():
    flips = iter([False, True] * 50)
    shaky = copy(harness, check=lambda *a: (next(flips), "coin"))
    assert diagnose(shaky, record(shaky, {"length": 3}, Walker()), Walker()).verdict == UNSTABLE


def test_budget_is_respected():
    d = diagnose(harness, broken_run(), Walker(), Settings(max_replays=30))
    assert d.verdict == BUDGET and d.replays <= 30


def test_luck_is_not_reported_as_a_cause():
    """The outcome is a coin toss at the end, so no earlier step can be the cause."""
    def coin(world, task, output):
        return world.moves[-1] == "right", "last turn"

    tossed = copy(harness, check=coin)
    model = Walker(at={5: 0.5})
    blamed = 0
    for seed in range(40):
        run = record(tossed, {"length": 6}, model, seed=seed)
        if not run.passed:
            d = diagnose(tossed, run, model, seed=seed)
            blamed += d.confirmed and d.step != 5
    assert blamed == 0


def test_a_persons_fix_gets_the_same_test():
    run = broken_run()
    assert try_fix(harness, run, Walker(), 4, move("right", 4)).confirmed
    assert not try_fix(harness, run, Walker(), 2, move("left", 2)).confirmed
    with pytest.raises(ValueError):
        try_fix(harness, run, Walker(), 4, move("wrong", 9))


# --- statistics

def test_statistics_match_known_values():
    assert fisher_greater(3, 4, 1, 4) == pytest.approx(17 / 70)
    assert fisher_greater(0, 5, 0, 5) == 1.0
    low, high = wilson(5, 10)
    assert low == pytest.approx(0.2366, abs=1e-3) and high == pytest.approx(0.7634, abs=1e-3)


# --- lessons

def test_only_proven_fixes_become_lessons(tmp_path):
    run = broken_run()
    d = diagnose(harness, run, Walker())
    lesson = make_lesson(run, d.proof)
    row = training_rows([lesson], "dpo")[0]
    assert row["prompt"] == run.steps[4].messages
    assert action_key(row["rejected"][0]) == action_key(run.steps[4].response)
    assert action_key(row["chosen"][0]) != action_key(row["rejected"][0])
    repaired = training_rows([lesson], "repaired")[0]["messages"]
    assert repaired[:len(row["prompt"])] == row["prompt"] and "wrong" not in json.dumps(repaired)
    for fmt in ("sft", "openai-dpo"):
        assert json.loads(to_jsonl(training_rows([lesson], fmt)))
    unproven = Proof(4, move("right", 4), 5, 12, 4, 12, 0.5, False)
    with pytest.raises(ValueError):
        make_lesson(run, unproven)

    saved = json.loads(write_tests([lesson], tmp_path)[0].read_text(encoding="utf-8"))
    assert run_lesson(saved, harness, Walker())["passes"] == 10
    bad = run_lesson(saved, harness, Walker(at={4: 1.0}))
    assert (bad["passes"], bad["repeated_mistake"]) == (0, 10)


# --- storage

def test_store_round_trip(tmp_path):
    store = Store(tmp_path / "a.db")
    run = broken_run()
    store.add(run)
    store.add(run)
    assert store.get(run.id) == run
    assert store.get("nope") is None
    d = diagnose(harness, run, Walker())
    store.save_diagnosis(d)
    assert store.diagnosis(run.id) == d
    store.save_lesson(make_lesson(run, d.proof))
    assert store.list(verdict=CONFIRMED)[0]["saved"] == 1
    assert store.summary() == {"runs": 1, "status": {"failed": 1}, "verdicts": {CONFIRMED: 1}, "lessons": 1,
                               "unsaved": 0, "waiting": 0}
    assert Run.from_dict(json.loads(json.dumps(run.to_dict()))) == run


def test_store_keeps_key_order(tmp_path):
    """A tool that lists a task's records in order must answer the same after loading."""
    store = Store(tmp_path / "o.db")
    run = Run(task={"b": 1, "a": 2}, steps=[Step([{"role": "user", "content": "x"}], {"z": 1, "c": 2})])
    store.add(run)
    loaded = store.get(run.id)
    assert list(loaded.task) == ["b", "a"] and list(loaded.steps[0].response) == ["z", "c"]


def test_a_promising_first_look_gets_a_second():
    """A fix that helps a shaky agent only some of the time needs more replays to prove."""
    run = broken_run(length=6, step=1)
    d = diagnose(harness, run, Walker(slip=0.2), seed=3)
    assert (d.verdict, d.step) == (CONFIRMED, 1)
    assert try_fix(harness, run, Walker(slip=0.2), 1, move("right", 1), Settings(confirm=4)).fixed_runs == 28


def test_storage_does_not_grow_with_the_square_of_the_run(tmp_path):
    def size(length):
        store = Store(tmp_path / f"{length}.db")
        run = record(harness, {"length": length}, Walker())
        store.add(run)
        rows = store._db.execute("SELECT SUM(LENGTH(messages)) FROM steps").fetchone()[0]
        assert store.get(run.id) == run
        return rows

    assert size(400) < 4.5 * size(100)
