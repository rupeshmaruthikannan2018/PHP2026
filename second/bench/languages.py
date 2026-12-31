"""Forget requests in Tamil, Hindi, Telugu, Malayalam, Kannada, Bengali, Marathi, Spanish, French and German, and in Tamil
and Hindi typed with English letters. The notes are in English, Tamil or Hindi.

The author wrote languages.json before the settings were final and scored it once. No native speaker has checked it.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from second_memory import Memory
from second_memory.dense import SmallModel
from second_memory.forgetting import forget_intent, plan


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--json", type=Path)
    p.add_argument("--show", action="store_true")
    a = p.parse_args()
    data = json.loads((Path(__file__).parent / "languages.json").read_text(encoding="utf-8"))
    model = SmallModel(os.environ["SECOND_MODEL"])
    exact = offered = total = 0
    with Memory(key=b"k" * 32, embedder=model) as m:
        missed = [t for t in data["asks"] if forget_intent(m, t) == "no"]
        wrong = [t for t in data["other"] if forget_intent(m, t) != "no"]
        for n, person in enumerate(data["people"]):
            for note in person["notes"]:
                m.remember(str(n), note, origin="user")
            for request, wanted in person["forget"]:
                found = plan(m, str(n), request)
                want = {person["notes"][k] for k in wanted}
                ticked = {x.text for x in found.matches}
                exact += ticked == want
                offered += want <= ticked | {x.text for x in found.maybe}
                total += 1
                if a.show and ticked != want:
                    print(request, sorted(ticked), "maybe", sorted(x.text for x in found.maybe), sep=" | ")
    out = {"forget requests recognised": f"{len(data['asks']) - len(missed)}/{len(data['asks'])}",
           "other sentences taken for one": f"{len(wrong)}/{len(data['other'])}",
           "exactly the right notes ticked": f"{exact}/{total}", "all the right notes on the list": f"{offered}/{total}"}
    if a.show:
        print("missed", missed, "wrong", wrong)
    print(json.dumps(out, indent=2))
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
