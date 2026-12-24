"""Correct worked examples for the shop desk, used to teach the starting agent."""
import json
import sys

from examples.shop_desk import harness, make_task
from faultline import record


class Expert:
    """Reads the answer from the task, so it can only write examples, never compete."""
    name = "expert"

    def __init__(self, task):
        self.plan = []
        asked = [oid for oid, order in task["orders"].items() if order["item"] in task["ticket"]]
        asked.sort(key=lambda oid: task["ticket"].index(task["orders"][oid]["item"]))
        if asked[0] not in task["ticket"]:
            self.plan.append(("find_orders", {"email": task["email"]}))
        for target in asked:
            old, new = task["orders"][target], task["want"][target]
            self.plan.append(("get_order", {"order_id": target}))
            if new["status"] != old["status"]:
                self.plan.append(("cancel_order", {"order_id": target}))
            if new["refunded"]:
                self.plan.append(("refund_order", {"order_id": target, "amount": int(new["refunded"])}))
            if new["address"] != old["address"]:
                self.plan.append(("change_address", {"order_id": target, "address": new["address"]}))
        self.plan.append(("close_ticket", {"outcome": task["outcome"]}))

    def __call__(self, messages, tools=None, seed=None, **_):
        name, args = self.plan[sum(m["role"] == "assistant" for m in messages)]
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call_0", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def examples(tasks):
    """One finished conversation per ticket; every decision in it is worth copying."""
    for task in tasks:
        run = record(harness, task, Expert(task))
        assert run.passed, run.reason
        last = run.steps[-1]
        yield {"messages": last.messages + [last.response], "learn": "every decision"}


if __name__ == "__main__":
    # Ticket numbers from one million up are used here and nowhere else.
    for row in examples(make_task(1_000_000 + i) for i in range(*map(int, sys.argv[1:3]))):
        print(json.dumps(row))
