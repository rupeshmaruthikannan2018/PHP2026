"""Second example agent: settles travel expense claims.

Its tools answer in JSON and its rules differ from the shop desk's, so it shows
what carries over to an agent that Faultline was not built around.
"""
from __future__ import annotations

import json
import random

from faultline import Harness

from .shop_desk import _tool

RULES = """You settle travel expense claims for employees. Use the tools, one tool call at a time.

Rules:
1. Find the claims with list_claims, then open each claim you were asked about with get_claim before you decide on it.
2. Pay a claim only if it has a receipt and is 60 days old or newer. Pay the full cost, but only 80 percent of it for meals.
3. Send any other claim back with return_claim: reason "no_receipt" if the receipt is missing, otherwise "too_old".
4. Leave claims alone that the employee did not mention.
5. Handle the claims in the order the employee named them.
6. Call finish once at the end, with result "all_paid", "some_paid" or "none_paid"."""

_TEXT = {"type": "string"}
TOOLS = [
    _tool("list_claims", "List an employee's open claims.", staff=_TEXT),
    _tool("get_claim", "Open one claim.", claim=_TEXT),
    _tool("pay_claim", "Pay a claim.", claim=_TEXT, amount={"type": "number"}),
    _tool("return_claim", "Send a claim back.", claim=_TEXT,
          reason={"type": "string", "enum": ["no_receipt", "too_old"]}),
    _tool("finish", "Finish. Call this last.",
          result={"type": "string", "enum": ["all_paid", "some_paid", "none_paid"]}),
]
ITEMS = {"taxi ride": "travel", "train ticket": "travel", "hotel night": "lodging", "airport parking": "travel",
         "client dinner": "meal", "team lunch": "meal", "conference pass": "events", "rental car": "travel"}
ASKS = ["Please settle the {}.", "I need the {} paid back.", "Can you look at my {}?", "The {} is still open."]


def make_task(number: int) -> dict:
    rng = random.Random(f"expense-{number}")
    staff = f"S{rng.randint(100, 999)}"
    claims = {f"C{n}": {"item": item, "category": ITEMS[item], "cost": rng.randint(2, 60) * 5,
                        "receipt": rng.random() < 0.75, "age_days": rng.randint(1, 80)}
              for n, item in zip(rng.sample(range(1000, 9999), 4), rng.sample(list(ITEMS), 4))}
    want, asks = {}, []
    for cid in rng.sample(list(claims), rng.choice([1, 2, 2, 3])):
        c = claims[cid]
        asks.append(rng.choice(ASKS).format(c["item"]))
        if c["receipt"] and c["age_days"] <= 60:
            want[cid] = ["paid", c["cost"] * 4 // 5 if c["category"] == "meal" else c["cost"]]
        else:
            want[cid] = ["returned", "too_old" if c["receipt"] else "no_receipt"]
    paid = sum(kind == "paid" for kind, _ in want.values())
    result = "all_paid" if paid == len(want) else "some_paid" if paid else "none_paid"
    return {"id": f"expense-{number}", "message": f"{' '.join(asks)} My staff number is {staff}.",
            "staff": staff, "claims": claims, "want": want, "result": result}


class Office:
    def __init__(self, task: dict):
        self.staff, self.claims, self.settled, self.result = task["staff"], task["claims"], {}, None

    def call(self, name: str, args) -> str:
        if name == "list_claims":
            found = self.claims if args["staff"] == self.staff else {}
            return json.dumps([{"claim": cid, "item": c["item"]} for cid, c in found.items()])
        if name == "finish":
            self.result = args["result"]
            return json.dumps({"finished": True})
        if name not in ("get_claim", "pay_claim", "return_claim"):
            raise ValueError(f"there is no tool called {name}")
        cid = args["claim"]
        if cid not in self.claims:
            raise ValueError(f"no claim {cid!r}")
        if name == "get_claim":
            return json.dumps({"claim": cid, **self.claims[cid]})
        self.settled.setdefault(cid, []).append(
            ["paid", float(args["amount"])] if name == "pay_claim" else ["returned", args["reason"]])
        return json.dumps({"claim": cid, "settled": True})


def agent(ctx, task):
    messages = [{"role": "system", "content": RULES}, {"role": "user", "content": task["message"]}]
    while True:
        reply = ctx.llm(messages, tools=TOOLS)
        messages.append(reply)
        if not reply.get("tool_calls"):
            return None
        for call in reply["tool_calls"]:
            name, args = call["function"]["name"], json.loads(call["function"]["arguments"])
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": ctx.tool(name, args)})
            if name == "finish":
                return args.get("result")


def check(office: Office, task: dict, output) -> tuple[bool, str]:
    for cid in {**task["want"], **office.settled}:
        want, got = [task["want"][cid]] if cid in task["want"] else [], office.settled.get(cid, [])
        if got != want:
            return False, f"claim {cid}: settled as {got}, should be {want}"
    if office.result != task["result"]:
        return False, f"finished as {office.result!r}, should be {task['result']!r}"
    return True, "every claim and the result are correct"


harness = Harness(world=Office, agent=agent, call_tool=Office.call, check=check, name="expense-desk", max_steps=14)
