"""Plays people who write short notes for a while, then looks at what the memory believes, finds and forgets.

Each round in tester.json was written after the code of the round before it was changed, and scored on the first run. When a round
finds faults they are fixed and a new round is written, so only the first run of the newest round says how good the program is.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from pathlib import Path

from second_memory import Memory
from second_memory.dense import SmallModel
from second_memory.extract import attribute_name
from second_memory.forgetting import forget_intent, is_question, plan


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--round", default="")
    p.add_argument("--json", type=Path)
    p.add_argument("--show", action="store_true")
    a = p.parse_args()
    rounds = json.loads((Path(__file__).parent / "tester.json").read_text(encoding="utf-8"))
    model = SmallModel(os.environ["SECOND_MODEL"])
    out = {}
    for name, people in rounds.items():
        if a.round and name != a.round:
            continue
        good: Counter[str] = Counter()
        total: Counter[str] = Counter()

        def score(what: str, ok: bool, *about: object, good: Counter[str] = good, total: Counter[str] = total,
                  name: str = name) -> None:
            total[what] += 1
            good[what] += ok
            if a.show and not ok:
                print(f"round {name}", what, *about, sep=" | ")

        for person in people:
            for part in ("facts", "fine"):  # "wi-fi password" and "wifi password" are one name
                names = [f"{who}.{attribute_name(what)}" for who, what in (x.split(".", 1) for x in person.get(part, []))]
                person[part] = dict(zip(names, person[part].values(), strict=True)) if part == "facts" else names
            with Memory(key=b"k" * 32, embedder=model) as m:
                unsure = []
                for note in person["notes"]:
                    r = m.remember("a", note, origin="user")
                    unsure += [(r.id, x) for x in r.unsure]

                def on_home(m: Memory = m) -> dict[str, str]:
                    return {f"{who}.{what}": value if isinstance(value, str) else ", ".join(value)
                            for who, facts in m.profile("a").items() for what, value in facts.items()}

                home = on_home()
                for what, value in person["facts"].items():
                    score("current facts right", home.get(what, "").lower() == value.lower(), what, value, home.get(what))
                for what, value in home.items():
                    score("no wrong fact", person["facts"].get(what, "").lower() == value.lower()
                          or what in person.get("fine", []),
                          what, value)
                for id, x in unsure:  # the owner says yes to what is right
                    if id and person["facts"].get(f"{x['entity']}.{x['attribute']}", "").lower() == x["value"].lower():
                        m.confirm("a", id, **x)
                answered = on_home()
                for what, value in person["facts"].items():
                    score("current facts right after the owner's answers", answered.get(what, "").lower() == value.lower(), what)
                for text in person["notes"]:
                    score("asked nothing about it", not any(m.get("a", id).text == text for id, _ in unsure if id), text)
                    score("a note is taken for a note", not is_question(m, text), text)
                for text in person["ask"]:
                    score("a question is taken for a question", is_question(m, text), text)
                for text in [*person["ask"], *person["notes"]]:
                    # The page shows a list to erase when it takes a text for a request.
                    score("not taken for a forget request", forget_intent(m, text) == "no", text)
                for question, answer in person["ask"].items():
                    r = m.recall("a", question)
                    first = r.hits[0].item.text if r.hits else ""
                    score("right note first" if answer else "says when nothing fits",
                          answer in first and r.answerable if answer else not r.answerable, question, answer, first, r.answerable)
                    if answer:  # the page shows three notes at once, also under "nothing fits well"
                        score("right note among the first three", any(answer in h.item.text for h in r.hits[:3]), question)
                for request, notes in person["forget"].items():
                    score("taken for a forget request", forget_intent(m, request) != "no", request)
                    found = plan(m, "a", request)
                    ticked = {x.text for x in found.matches}
                    score("nothing wrong ticked", ticked <= set(notes), request, ticked - set(notes))
                    listed = ticked | {x.text for x in found.maybe}
                    score("all of it on the list", set(notes) <= listed, request, set(notes) - listed)
        out[f"round {name}"] = {k: f"{good[k]}/{total[k]}" for k in total}
    print(json.dumps(out, indent=2))
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
