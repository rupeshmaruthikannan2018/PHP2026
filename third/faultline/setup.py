"""Settings kept in ``faultline.json``, so that they are typed once, and the starter files of `faultline init`."""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

FILE = "faultline.json"
KEYS = ("harness", "tasks", "url", "model", "key_env", "db", "temperature", "max_tokens", "workers", "param", "helper",
        "helper_url", "rules", "count", "price", "rubric", "program", "folder", "check", "irreversible", "ignore", "keep", "skip", "env", "timeout",
        "isolation", "readable", "service", "pass_env")
LISTS = ("irreversible", "ignore", "keep", "skip", "readable", "service", "pass_env")

STARTER = '''"""Your agent, described for Faultline. This small example works as it is: replace it piece by piece."""
import json
import random
import re

from faultline import Harness

TOOLS = [{"type": "function", "function": {
    "name": "get_price", "description": "Price of one item.",
    "parameters": {"type": "object", "properties": {"item": {"type": "string"}}, "required": ["item"]}}}]


def make_task(number):
    """Task number 0, 1, 2 ... The same number must always give the same task."""
    pick = random.Random(number)
    prices = {item: pick.randint(2, 40) for item in ("pen", "cup", "lamp", "book")}
    item, other = pick.sample(sorted(prices), 2)
    many, more = pick.randint(2, 9), pick.randint(2, 9)
    return {"prices": prices, "question": f"What do {many} x {item} and {more} x {other} cost together?",
            "answer": many * prices[item] + more * prices[other]}


class Sandbox:
    """What the tools work on. A fresh one is made for every replay, so nothing real is touched."""

    def __init__(self, task):
        self.prices = task["prices"]

    def call(self, name, args):
        if name == "get_price":
            return str(self.prices[args["item"]])
        raise ValueError(f"there is no tool called {name}")


def agent(ctx, task):
    """Your agent loop. Ask the model with ctx.llm and use tools with ctx.tool, so both are recorded."""
    messages = [{"role": "system", "content": "Look up prices with the tool. End with the total as a number."},
                {"role": "user", "content": task["question"]}]
    while True:
        reply = ctx.llm(messages, tools=TOOLS)
        messages.append(reply)
        if not reply.get("tool_calls"):
            return reply["content"]
        for call in reply["tool_calls"]:
            result = ctx.tool(call["function"]["name"], json.loads(call["function"]["arguments"]))
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})


def check(sandbox, task, output):
    """Did it work, and if not, why?"""
    numbers = re.findall(r"\\d+", str(output).replace(",", ""))
    return str(task["answer"]) in numbers, f"the total should be {task['answer']}"


harness = Harness(world=Sandbox, agent=agent, call_tool=Sandbox.call, check=check, name="my-agent",
                  irreversible=frozenset())  # names of tools a replay must never repeat, such as "send_email"
'''


def load(folder: Path | str = ".") -> dict:
    """Settings from ``faultline.json``, if there is one. Anything wrong in it is explained."""
    path = Path(folder) / FILE
    if not path.is_file():
        return {}
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as err:
        raise SystemExit(f"{FILE} is not valid JSON: {err}") from None
    if not isinstance(saved, dict):
        raise SystemExit(f"{FILE} should hold names and values, like {{\"model\": \"my-model\"}}")
    for key in saved:
        if key not in KEYS:
            near = difflib.get_close_matches(key, KEYS, 1)
            raise SystemExit(f"{FILE} has an unknown setting {key!r}." + (f" Did you mean {near[0]!r}?" if near else f" It can hold: {', '.join(KEYS)}"))
    if isinstance(saved.get("param"), dict):
        saved["param"] = [f"{k}={json.dumps(v)}" for k, v in saved["param"].items()]
    if isinstance(saved.get("env"), dict):
        saved["env"] = [f"{k}={v}" for k, v in saved["env"].items()]
    for key in LISTS:
        if isinstance(saved.get(key), str):
            saved[key] = [saved[key]]
    if isinstance(saved.get("price"), list):
        saved["price"] = ",".join(map(str, saved["price"]))
    return {k: v for k, v in saved.items() if v is not None}


def price(text: str) -> tuple[float, float, str]:
    """"0.15,0.60" or "\u20b912,\u20b950": what a million tokens cost to read and to write, and the currency."""
    found = re.fullmatch(r"\s*([^\d\s.,]*)\s*(\d+(?:\.\d+)?)\s*,\s*[^\d\s.,]*\s*(\d+(?:\.\d+)?)\s*", text)
    if not found:
        raise SystemExit(f"write the price {text!r} as two numbers, what a million tokens cost to read and to write, such as 0.15,0.60")
    return float(found[2]), float(found[3]), found[1] or "$"


def key_name(text: str) -> str:
    """The name of an environment variable. A key pasted by mistake is refused, so it never lands in the file."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,60}", text) or re.search(r"\d.*[a-z].*\d", text):
        raise SystemExit("That looks like the key itself. Give the name of the environment variable that holds it, such as "
                         "MY_API_KEY. The key is not saved.")
    return text


def write(folder: Path | str, settings: dict) -> list[str]:
    """Write the settings, and a starter agent when no agent was named. An existing file is never replaced."""
    folder, made = Path(folder), []
    if (folder / FILE).exists():
        raise SystemExit(f"{FILE} is already here. Change it in an editor, or delete it to start again.")
    if not settings.get("harness") and not settings.get("program"):
        settings = {**settings, "harness": "my_agent:harness", "tasks": settings.get("tasks") or "my_agent:make_task"}
        if not (folder / "my_agent.py").exists():
            (folder / "my_agent.py").write_text(STARTER, encoding="utf-8")
            made.append("my_agent.py")
    order = [k for k in KEYS if settings.get(k)]
    (folder / FILE).write_text(json.dumps({k: settings[k] for k in order}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return [*made, FILE]
