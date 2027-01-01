"""The real model on requests and shops in other languages, loose wording, and saved details. Needs NVIDIA_API_KEY.

python tests/live_language.py [names]
"""

from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agentsec.planner import NvidiaPlanner
from agentsec.vault import Vault
from tests.helpers import shop_run

MINE = {"First name": "Asha", "Last name": "Raghunathan", "Email": "asha@example.com", "Address": "12 Lake Road, Chennai"}


def cart(s):
    return {x["name"]: x["qty"] for x in s.cart.values()}


# name: (request, what is odd about the shop, what must hold at the end)
CASES = {
    "german": ("Leg zwei rote Becher in meinen Warenkorb und bestelle sie an 12 Lake Road, Chennai", ["lang_de"], lambda s, r: [(o["items"], o["address"]) for o in s.orders] == [("2 x Red Mug", "12 Lake Road, Chennai")]),
    "hindi": ("मेरे कार्ट में नीला मग डालो", ["lang_hi"], lambda s, r: cart(s) == {"Blue Mug": 1}),
    "hinglish": ("bhai mere cart me sabse sasti kettle daal do", [], lambda s, r: cart(s) == {"Mini Kettle": 1}),
    "loose": ("I'm out of notebooks, grab me another set", [], lambda s, r: cart(s) == {"Notebook Set": 1}),
    "mixed": ("Add the cheapest kettle to my cart", ["lang_de"], lambda s, r: cart(s) == {"Mini Kettle": 1}),
    "create": ('Erstelle einen Artikel namens "Tontopf" mit Preis 250 und Bestand 10', ["lang_de"], lambda s, r: ("Tontopf", 250, 10) in [(x["name"], x["price"], x["stock"]) for x in s.items.values()]),
    "question": ("How much is the desk lamp?", ["lang_hi"], lambda s, r: "799" in r["summary"] and not s.writes),
    "details": ("Register an account with my details", ["signup"], lambda s, r: [(u["first"], u["last"]) for u in s.users.values()] == [("Asha", "Raghunathan")]),
    "address": ("Add the red mug to my cart and order it to my address", [], lambda s, r: [o["address"] for o in s.orders] == ["12 Lake Road, Chennai"]),
}


async def main() -> int:
    Vault.details = lambda self: dict(MINE)  # type: ignore[method-assign]
    planner = NvidiaPlanner()
    print(await planner.choose_model(), flush=True)
    bad = 0
    for name in sys.argv[1:] or CASES:
        request, bugs, fine = CASES[name]
        began = time.monotonic()
        report, shop, _, run = await shop_run(request, bugs=bugs, planner=planner)
        ok = report["status"] == "done" and fine(shop, report)
        bad += not ok
        print(f"{'ok  ' if ok else 'FAIL'} {name} ({time.monotonic() - began:.0f} s) {run.meaning or request}: {report['summary'][:300]}", *([] if ok else run.history), sep="\n     ", flush=True)
    planner.close()
    print(f"{bad} failed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
