import json

import pytest

from bench.expert import Expert, examples
from examples.shop_desk import Desk, check, harness, make_task
from faultline import record


def test_every_ticket_can_be_solved_and_has_one_right_answer():
    outcomes = set()
    for n in range(300):
        task = make_task(n)
        assert task == make_task(n)
        run = record(harness, task, Expert(task))
        assert run.passed, (task["ticket"], run.reason)
        outcomes.add(task["outcome"])
        assert not check(Desk(task), task, None)[0]  # doing nothing never passes
    assert outcomes == {"done", "partly", "declined"}


def test_wrong_changes_are_caught():
    task = next(t for t in map(make_task, range(100)) if t["outcome"] == "declined")
    desk = Desk(task)
    desk.call("cancel_order", {"order_id": next(iter(task["orders"]))})
    desk.call("close_ticket", {"outcome": "declined"})
    assert not check(desk, task, None)[0]


def test_teaching_examples_end_in_a_decision():
    row = next(examples([make_task(1)]))
    assert row["messages"][-1]["tool_calls"][0]["function"]["name"] == "close_ticket"
    json.dumps(row)


def test_the_desk_explains_bad_calls():
    desk = Desk(make_task(1))
    for name, args in [("get_order", {"order_id": "A1"}), ("fly", {}), ("get_order", "text")]:
        with pytest.raises(ValueError):
            desk.call(name, args)
