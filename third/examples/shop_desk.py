"""Example agent: a support desk that handles order tickets with tools.

Every ticket has one correct end state, so success is checked against the
order book itself and not by asking another model.
"""
from __future__ import annotations

import json
import random

from faultline import Harness

RULES = """You are a support agent for an online shop. Handle the customer's ticket using the tools, one tool call at a time.

Rules:
1. Look up the order with get_order before you change anything. If the customer gave no order number, use find_orders with their email first.
2. Cancel an order only if its status is "processing".
3. Refund an order only if its status is "delivered" and it was delivered 30 days ago or less. Refund the full total. If the item was opened, refund half of the total.
4. Change an address only if the status is "processing".
5. If the rules do not allow what the customer wants, change nothing.
6. Handle the requests in the order the customer made them.
7. Finish by calling close_ticket once, with outcome "done" if you did everything asked, "partly" if the rules allowed only some of it, or "declined" if they allowed none."""


def _tool(name, description, **props):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": props, "required": list(props)}}}


_ID = {"type": "string"}
TOOLS = [
    _tool("find_orders", "List the orders of a customer.", email={"type": "string"}),
    _tool("get_order", "Show one order in full.", order_id=_ID),
    _tool("cancel_order", "Cancel an order.", order_id=_ID),
    _tool("refund_order", "Refund an order.", order_id=_ID, amount={"type": "number"}),
    _tool("change_address", "Change the delivery address.", order_id=_ID, address={"type": "string"}),
    _tool("close_ticket", "Close the ticket. Call this last.",
          outcome={"type": "string", "enum": ["done", "partly", "declined"]}),
]

ITEMS = ["desk lamp", "backpack", "headphones", "coffee grinder", "rain jacket", "keyboard",
         "yoga mat", "water bottle", "phone stand", "running shoes"]
NAMES = ["asha", "ben", "chen", "divya", "elena", "farid", "grace", "hiro", "ines", "jonas"]
STREETS = ["Hill Road", "Lake Street", "Station Road", "Park Lane", "Mill Street"]


def make_task(number: int) -> dict:
    """Ticket ``number``. The same number always gives the same ticket."""
    rng = random.Random(f"shop-{number}")
    email = f"{rng.choice(NAMES)}{rng.randint(10, 99)}@example.com"
    ids = [f"A{n}" for n in rng.sample(range(1000, 9999), 3)]
    items = rng.sample(ITEMS, 3)
    orders = {}
    for oid, item in zip(ids, items):
        status = rng.choice(["processing", "shipped", "delivered", "delivered"])
        orders[oid] = {"item": item, "status": status, "total": rng.randint(5, 90) * 2,
                       "delivered_days_ago": rng.randint(1, 60) if status == "delivered" else None,
                       "address": f"{rng.randint(1, 99)} {rng.choice(STREETS)}", "refunded": 0}
    by_email = rng.random() < 0.5
    want = json.loads(json.dumps(orders))
    asks, allowed = [], []
    for target in rng.sample(ids, rng.choice([1, 2, 2, 3])):
        order = orders[target]
        kind = rng.choice(["cancel", "refund", "refund", "refund_opened", "address"])
        if rng.random() < 0.6:  # keep a healthy share of requests the rules do allow
            if kind.startswith("refund"):
                order.update(status="delivered", delivered_days_ago=rng.randint(1, 30))
            else:
                order.update(status="processing", delivered_days_ago=None)
        what = order["item"] if by_email else f"{order['item']} ({target})"
        address = f"{rng.randint(1, 99)} {rng.choice(STREETS)}"
        asks.append({
            "cancel": f"Please cancel the {what}.",
            "refund": f"I want a refund for the {what}, it is unopened.",
            "refund_opened": f"I want a refund for the {what}, I have opened it.",
            "address": f"Please send the {what} to {address} instead.",
        }[kind])
        if kind.startswith("refund"):
            allowed.append(order["status"] == "delivered" and order["delivered_days_ago"] <= 30)
        else:
            allowed.append(order["status"] == "processing")
        want[target] = dict(order)
        if allowed[-1]:
            if kind == "cancel":
                want[target]["status"] = "cancelled"
            elif kind == "address":
                want[target]["address"] = address
            else:
                want[target]["refunded"] = order["total"] / (2 if kind == "refund_opened" else 1)
    text = " ".join(asks) + (f" My email is {email}." if by_email else "")
    outcome = "done" if all(allowed) else "partly" if any(allowed) else "declined"
    return {"id": f"shop-{number}", "ticket": text, "email": email, "orders": orders,
            "want": want, "outcome": outcome}


class Desk:
    def __init__(self, task: dict):
        self.email = task["email"]
        self.orders = json.loads(json.dumps(task["orders"]))
        self.outcome = None

    def _order(self, args):
        oid = str(args.get("order_id", "")).strip().lstrip("#")
        if oid not in self.orders:
            raise ValueError(f"no order {oid!r}")
        return oid, self.orders[oid]

    def call(self, name: str, args) -> str:
        if not isinstance(args, dict):
            raise ValueError("arguments must be an object")
        if name == "find_orders":
            if str(args.get("email", "")).strip().lower() != self.email:
                return "No orders for that email."
            return "\n".join(f"{oid}: {o['item']}" for oid, o in self.orders.items())
        if name == "get_order":
            oid, o = self._order(args)
            when = f", delivered {o['delivered_days_ago']} days ago" if o["delivered_days_ago"] else ""
            return f"Order {oid}: {o['item']}, status {o['status']}{when}, total ${o['total']}, address {o['address']}"
        if name == "cancel_order":
            oid, o = self._order(args)
            o["status"] = "cancelled"
            return f"Order {oid} cancelled."
        if name == "refund_order":
            oid, o = self._order(args)
            o["refunded"] += float(args.get("amount", 0))
            return f"Refunded ${args.get('amount')} for order {oid}."
        if name == "change_address":
            oid, o = self._order(args)
            o["address"] = str(args.get("address", "")).strip()
            return f"Address of order {oid} changed."
        if name == "close_ticket":
            self.outcome = args.get("outcome")
            return "Ticket closed."
        raise ValueError(f"there is no tool called {name}")


def agent(ctx, task):
    messages = [{"role": "system", "content": RULES}, {"role": "user", "content": task["ticket"]}]
    silent = 0
    while silent < 2:  # two replies in a row without a tool call: the agent has given up
        reply = ctx.llm(messages, tools=TOOLS)
        messages.append(reply)
        silent = 0 if reply.get("tool_calls") else silent + 1
        if silent:
            messages.append({"role": "user", "content": "Use a tool. If you are finished, call close_ticket."})
            continue
        for call in reply["tool_calls"]:
            try:
                args = json.loads(call["function"]["arguments"])
            except ValueError:
                args = call["function"]["arguments"]
            result = ctx.tool(call["function"]["name"], args)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
            if call["function"]["name"] == "close_ticket" and not result.startswith("Error"):
                return args.get("outcome")
    return None


def check(desk: Desk, task: dict, output) -> tuple[bool, str]:
    for oid, want in task["want"].items():
        got = desk.orders[oid]
        for field, value in want.items():
            if got[field] != value:
                return False, f"order {oid}: {field} is {got[field]!r}, should be {value!r}"
    if desk.outcome is None:
        return False, "the ticket was never closed"
    if desk.outcome != task["outcome"]:
        return False, f"closed as {desk.outcome!r}, should be {task['outcome']!r}"
    return True, "the order book and the outcome are correct"


harness = Harness(world=Desk, agent=agent, call_tool=Desk.call, check=check, name="shop-desk", max_steps=14)
