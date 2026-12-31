"""Can a language model tell which older notes a new one makes outdated?

Half of the pairs are updates that share few words, which the rules in ``bench/updates.py`` miss. The other
half can both be true, so marking them is a mistake. ``--first`` runs the set that was used to improve the
prompt; the default set was written afterwards and scored on its first run. Needs SECOND_LLM_URL and
SECOND_LLM_MODEL.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from second_memory import Memory, llm

OTHERS = ("I have two brothers.", "My laptop is five years old.", "I like films by Mani Ratnam.")
FIRST_UPDATES = [
    ("I go for a run every morning before work.", "I tore a knee ligament and cannot run until next year."),
    ("I drive my scooter to the office.", "I sold the scooter last week."),
    ("I am studying for the CA final exam.", "I passed the CA final yesterday!"),
    ("We are planning the wedding for December.", "The wedding was lovely, thank you for the help."),
    ("My flatmate Karan pays half of the rent.", "Karan moved out, I have the flat to myself."),
    ("I am looking for a job in data analysis.", "I signed the offer from Freshworks and start Monday."),
    ("My son is in class 10.", "My son just finished school and joined college."),
    ("I eat chicken on weekends.", "I have been fully vegetarian since January."),
    ("Our office is on MG Road.", "The company shifted everyone to the Whitefield campus."),
    ("I pay for a gym membership.", "I cancelled the gym and exercise at home."),
]
FIRST_BOTH = [
    ("I drink filter coffee in the morning.", "I had a great mango lassi today."),
    ("My sister lives in Madurai.", "My cousin moved to Mysuru."),
    ("I play badminton on Sundays.", "I started learning chess."),
    ("I work as a nurse.", "I volunteer at a library on Saturdays."),
    ("My car is a red Swift.", "I bought a bicycle for my daughter."),
    ("I speak Tamil at home.", "I am taking a German course."),
    ("I am allergic to dust.", "I got my flu vaccine yesterday."),
    ("I visited Ooty in May.", "I visited Goa in October."),
    ("My manager is Leela.", "My team has a new intern called Dev."),
    ("I read the news every evening.", "I finished a novel by Perumal Murugan."),
]

UPDATES = [
    ("I take the 7:40 local train to work.", "I work from home for good now."),
    ("My grandmother stays with us.", "Paati went back to live with my uncle in Trichy."),
    ("I am saving up for a DSLR camera.", "The new camera arrived, I love it!"),
    ("Priya and I are engaged.", "Priya and I called it off."),
    ("I am taking antibiotics twice a day.", "I finished the last tablet, all clear."),
    ("I write my code in Vim.", "I do all my programming in Zed these days."),
    ("Our baby is due in March.", "Little Aarav was born on Tuesday."),
    ("I coach the school cricket team.", "Someone else took over as coach this season."),
    ("My broadband is from ACT.", "We switched the internet to Airtel Fiber."),
    ("I am on the night shift.", "They finally gave me day hours."),
]
BOTH = [
    ("I take the bus to college.", "I bought new running shoes."),
    ("My grandfather was a teacher.", "My uncle runs a bakery."),
    ("I like watching Test cricket.", "I went to a football match on Sunday."),
    ("I have a dog called Bruno.", "My neighbour got a parrot."),
    ("I am learning the violin.", "I sang at my cousin's birthday."),
    ("I use Python at work.", "I wrote a small game in Rust for fun."),
    ("My daughter is in class 4.", "My niece started kindergarten."),
    ("I drink green tea after lunch.", "I tried making sourdough bread."),
    ("My broadband is from ACT.", "I changed my phone case."),
    ("I keep a diary.", "I read a biography of Kalam last week."),
]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--json", type=Path)
    p.add_argument("--first", action="store_true")
    a = p.parse_args()
    sets = (FIRST_UPDATES, FIRST_BOTH) if a.first else (UPDATES, BOTH)
    chat = llm.from_env()
    if chat is None:
        raise SystemExit("set SECOND_LLM_URL and SECOND_LLM_MODEL")
    out = {}
    for name, pairs in (("updates", sets[0]), ("both_true", sets[1])):
        marked = wrong = 0
        for old, new in pairs:
            with Memory(key=b"k" * 32) as m:
                for n, t in enumerate(OTHERS):
                    m.remember("a", t, origin="user", at=f"2025-01-0{n + 1}")
                first = m.remember("a", old, origin="user", at="2025-02-01")
                second = m.remember("a", new, origin="user", at="2025-06-01")
                chosen = llm.reconcile(m, "a", second.id or "", chat)
                facts = {i.id for i in m.items("a") if first.id in i.parents}
                hit = first.id in chosen or bool(facts & set(chosen))
                marked += hit
                wrong += bool(set(chosen) - facts - {first.id})
                print(name, hit, len(chosen), "|", old, "|", new, flush=True)
        out[name] = {"pairs": len(pairs), "older_note_marked": marked, "another_note_marked": wrong}
    print(out)
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
