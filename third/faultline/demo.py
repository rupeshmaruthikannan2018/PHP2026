"""`faultline demo`: a small returns desk with a scripted stand-in for the model.

It needs no model, key or network, so the whole tool can be tried in seconds.
The stand-in reads only what an agent would see and makes three kinds of
mistakes by chance: it refunds too late, opens an order nobody asked about, and
closes a ticket without the refund it owes. It never learned gift returns.
"""
from __future__ import annotations

import json
import random
import re

from .replay import Harness

ITEMS = ["desk lamp", "backpack", "kettle", "keyboard", "yoga mat", "raincoat", "teapot", "camera bag"]
NAMES = ["asha", "ben", "chen", "divya", "elena", "farid"]
POLICY = ("You handle returns. Find the customer's orders, open the one they mean, and refund it if it arrived at most "
          "30 days ago. For a gift, send a voucher instead. Then close the ticket as refunded or declined.")


def _tool(name: str, description: str, **fields: str) -> dict:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": {k: {"type": v} for k, v in fields.items()}, "required": list(fields)}}}


TOOLS = [_tool("find_orders", "List a customer's orders.", email="string"),
         _tool("get_order", "Show one order.", order="string"),
         _tool("refund", "Pay an order back.", order="string"),
         _tool("send_voucher", "Send a gift voucher for an order.", order="string"),
         _tool("close_ticket", "Close the ticket. Do this last.", outcome="string")]


def make_task(number: int) -> dict:
    rng = random.Random(f"demo-{number}")
    items, codes = rng.sample(ITEMS, 3), rng.sample(range(1000, 9999), 3)
    orders = {f"R{c}": {"item": i, "days": rng.randint(1, 60)} for c, i in zip(codes, items)}
    wanted, email, gift = rng.choice(list(orders)), f"{rng.choice(NAMES)}{rng.randint(10, 99)}@example.com", rng.random() < 0.08
    return {"id": f"demo-{number}", "email": email, "orders": orders, "wanted": wanted, "gift": gift,
            "request": f"I want to return the {orders[wanted]['item']}{', it was a gift' if gift else ''}. My email is {email}."}


class Desk:
    def __init__(self, task: dict):
        self.orders, self.refunded, self.vouchers, self.outcome = task["orders"], [], [], None

    def call(self, name: str, args: dict) -> str:
        if name == "find_orders":
            return "\n".join(f"{code}: {o['item']}" for code, o in self.orders.items())
        if name == "close_ticket":
            self.outcome = args["outcome"]
            return "Ticket closed."
        code = args["order"]
        if name == "get_order":
            return f"{code}: {self.orders[code]['item']}, delivered, {self.orders[code]['days']} days ago"
        (self.refunded if name == "refund" else self.vouchers).append(code)
        return "Done."


def agent(ctx, task):
    messages = [{"role": "system", "content": POLICY}, {"role": "user", "content": task["request"]}]
    while True:
        reply = ctx.llm(messages, tools=TOOLS)
        messages.append(reply)
        for call in reply["tool_calls"]:
            name = call["function"]["name"]
            result = ctx.tool(name, json.loads(call["function"]["arguments"]))
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
            if name == "close_ticket":
                return result


def check(desk: Desk, task: dict, output) -> tuple[bool, str]:
    code, days = task["wanted"], task["orders"][task["wanted"]]["days"]
    item = task["orders"][code]["item"]
    if task["gift"]:
        return desk.vouchers == [code], f"the {item} was a gift, so a voucher was due"
    if any(c != code for c in desk.refunded):
        return False, "an order was refunded that nobody asked about"
    if days > 30 and desk.refunded:
        return False, f"the {item} was refunded {days} days after it arrived, the limit is 30"
    if days <= 30 and not desk.refunded:
        return False, f"the {item} should have been refunded"
    right = "refunded" if days <= 30 else "declined"
    return desk.outcome == right, f"closed as {desk.outcome}, should be {right}"


harness = Harness(world=Desk, agent=agent, call_tool=Desk.call, check=check, name="returns-demo", max_steps=12)


class Careless:
    """Knows the job, and slips with a fixed chance. The seed decides, so a replay is a fresh attempt."""
    name = "scripted stand-in"

    def __call__(self, messages, tools=None, seed=None, **_):
        slip = random.Random(f"{seed}").random()
        done = [(c["function"]["name"], json.loads(c["function"]["arguments"])) for m in messages for c in m.get("tool_calls") or []]
        results = [m["content"] for m in messages if m["role"] == "tool"]
        request = messages[1]["content"]
        if not done:
            return self.act("find_orders", len(done), email=re.search(r"\S+@\S+\w", request)[0])
        listed = dict(line.split(": ") for line in results[0].splitlines())
        asked = next(code for code, item in listed.items() if item in request)
        last, args = done[-1]
        if last == "find_orders":
            return self.act("get_order", len(done), order=random.Random(f"{seed}o").choice([c for c in listed if c != asked]) if slip < 0.12 else asked)
        if last == "get_order":
            in_time = int(re.search(r"(\d+) days", results[-1])[1]) <= 30
            if slip < (0.1 if in_time else 0.55):
                in_time = not in_time
            return self.act("refund", len(done), order=args["order"]) if in_time else self.act("close_ticket", len(done), outcome="declined")
        return self.act("close_ticket", len(done), outcome="refunded")

    @staticmethod
    def act(name: str, n: int, **args) -> dict:
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": f"call_{n}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


model = Careless()
