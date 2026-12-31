"""A tiny agent whose true breaking step is known, so diagnoses can be marked."""
import json
import random

from faultline import Harness

TOOL = {"type": "function", "function": {"name": "move", "parameters": {"type": "object"}}}


def move(way, n):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": f"c{n}", "type": "function", "function": {"name": "move", "arguments": json.dumps({"way": way})}}]}


class World:
    def __init__(self, task):
        self.moves = []


def agent(ctx, task):
    messages = [{"role": "user", "content": "walk"}]
    for _ in range(task["length"]):
        reply = ctx.llm(messages, tools=[TOOL])
        messages.append(reply)
        for call in reply["tool_calls"]:
            args = json.loads(call["function"]["arguments"])
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": ctx.tool("move", args)})
    return "arrived"


def call_tool(world, name, args):
    world.moves.append(args["way"])
    return f"moved {args['way']}"


def check(world, task, output):
    wrong = [i for i, m in enumerate(world.moves) if m == "wrong"]
    return not wrong, f"wrong turn at {wrong}" if wrong else "ok"


harness = Harness(World, agent, call_tool, check, name="toy", max_steps=1000)


class Walker:
    """Takes a wrong turn with a set chance at each step."""
    name = "walker"

    def __init__(self, slip=0.0, at=None):
        self.slip, self.at = slip, at or {}

    def __call__(self, messages, tools=None, seed=None, **_):
        step = sum(m["role"] == "assistant" for m in messages)
        wrong = random.Random(f"{seed}").random() < self.at.get(step, self.slip)
        return move("wrong" if wrong else "right", step)
