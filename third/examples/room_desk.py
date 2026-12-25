"""Third example agent: books meeting rooms.

Short enough for a small model straight from the shop, with no teaching, so
Faultline can be tried on a model nobody prepared for it.
"""
from __future__ import annotations

import json
import random

from faultline import Harness

from .shop_desk import _tool

RULES = ("You book meeting rooms with tools. First check a room with room_status. Book it with book_room only if "
         "it is free and has enough seats. If not, check the next room the user named. Book one room only. "
         "If no room fits, book nothing. When you are done, answer with one short sentence.")
_PLACE = {"room": {"type": "string"}, "hour": {"type": "integer"}}
TOOLS = [_tool("room_status", "Seats of a room, and whether it is free at an hour.", **_PLACE),
         _tool("book_room", "Book a room at an hour.", **_PLACE)]
ROOMS = ["Blue", "Green", "Red", "Amber", "Violet", "Silver"]


def make_task(number: int) -> dict:
    rng = random.Random(f"room-{number}")
    names, people, hour = rng.sample(ROOMS, 2), rng.randint(3, 12), rng.randint(8, 18)
    rooms = {n: {"seats": rng.choice([4, 8, 12, 16]), "free": rng.random() < 0.65} for n in names}
    fits = [n for n in names if rooms[n]["free"] and rooms[n]["seats"] >= people]
    return {"id": f"room-{number}", "rooms": rooms, "hour": hour, "want": fits[:1],
            "request": f"We are {people} people. Please book {names[0]} at {hour}:00, or {names[1]} if {names[0]} does not fit."}


class Building:
    def __init__(self, task: dict):
        self.rooms, self.hour, self.booked = task["rooms"], task["hour"], []

    def call(self, name: str, args) -> str:
        room, hour = str(args["room"]).removesuffix(" room").strip().title(), int(args["hour"])
        if room not in self.rooms:
            raise ValueError(f"there is no room {room}")
        if name == "room_status":
            r = self.rooms[room]
            free = r["free"] or hour != self.hour
            return f"{room} at {hour}:00 is {'free' if free else 'taken'}, {r['seats']} seats"
        if name == "book_room":
            self.booked.append([room, hour])
            return f"Booked {room} at {hour}:00"
        raise ValueError(f"there is no tool called {name}")


def agent(ctx, task):
    messages = [{"role": "system", "content": RULES}, {"role": "user", "content": task["request"]}]
    while True:
        reply = ctx.llm(messages, tools=TOOLS)
        messages.append(reply)
        if not reply.get("tool_calls"):
            return reply["content"]
        for call in reply["tool_calls"]:
            try:
                args = json.loads(call["function"]["arguments"])
            except ValueError:
                args = {}
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": ctx.tool(call["function"]["name"], args)})


def check(building: Building, task: dict, output) -> tuple[bool, str]:
    want = [[room, task["hour"]] for room in task["want"]]
    return building.booked == want, f"booked {building.booked or 'nothing'}, should be {want or 'nothing'}"


harness = Harness(world=Building, agent=agent, call_tool=Building.call, check=check, name="room-desk", max_steps=8)
