"""Correct worked examples, used to teach the starting agents: `python -m bench.expert FIRST LAST [expense]`."""
import json
import sys

from examples import expense_desk, shop_desk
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


class ExpenseExpert(Expert):
    def __init__(self, task):
        self.plan = [("list_claims", {"staff": task["staff"]})]
        for cid, (kind, detail) in task["want"].items():
            self.plan.append(("get_claim", {"claim": cid}))
            self.plan.append(("pay_claim", {"claim": cid, "amount": detail}) if kind == "paid"
                             else ("return_claim", {"claim": cid, "reason": detail}))
        self.plan.append(("finish", {"result": task["result"]}))


def examples(tasks, harness=shop_desk.harness, expert=Expert):
    """One finished conversation per ticket; every decision in it is worth copying."""
    for task in tasks:
        run = record(harness, task, expert(task))
        assert run.passed, run.reason
        last = run.steps[-1]
        yield {"messages": last.messages + [last.response], "learn": "every decision"}


if __name__ == "__main__":
    # Ticket numbers from one million up are used here and nowhere else.
    numbers = range(*(1_000_000 + int(n) for n in sys.argv[1:3]))
    if sys.argv[3:] == ["expense"]:
        rows = examples(map(expense_desk.make_task, numbers), expense_desk.harness, ExpenseExpert)
    else:
        rows = examples(map(shop_desk.make_task, numbers))
    for row in rows:
        print(json.dumps(row))
