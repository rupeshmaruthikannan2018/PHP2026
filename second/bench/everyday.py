# ruff: noqa: E501
"""How well does it cope with notes typed the way people type on a phone? Three made-up people.

The author of this project wrote these after changing the code and scored them on the first run, so read this as a check of
behaviour, not as an independent score. Do not tune on them.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from second_memory import Memory
from second_memory.forgetting import plan

# notes; facts that must be current; question and words of the right first result; questions nothing answers;
# forget requests and the numbers of the notes that should be offered
PEOPLE = [
    {"notes": ["im staying in a hostel in coimbatore", "my brother's name is Dinesh", "dinesh works at tcs", "i hate bitter gourd",
               "my laptop charger is with Sneha", "i shifted to madurai yesterday", "college fees is 45000", "my roll number is 21CS084",
               "dad's phone number is 9444012345", "i play badminton every evening", "my contact number is 8012345678"],
     "facts": [("user", "home", "madurai"), ("user", "phone", "8012345678"), ("user", "roll number", "21cs084"), ("dad", "phone", "9444012345"), ("brother", "name", "dinesh")],
     "ask": [("where am i staying", "madurai"), ("whats my brothers name", "dinesh"), ("who has my charger", "sneha"), ("how much is the college fees", "45000"),
             ("what is dads phone number", "9444012345"), ("what is my phone number", "8012345678"), ("where does dinesh work", "tcs"), ("which vegetable do i hate", "bitter gourd")],
     "unknown": ["what is the capital of japan", "what is my passport number", "which movie did i watch last night"],
     "forget": [("delete everything about my brother", [1]), ("forget my roll number", [7]), ("forget everything about badminton", [9]), ("erase all my notes about sneha", [4])]},
    {"notes": ["I'm working in a bakery now", "my landlord's number is 7012312312", "rent is 8500 per month", "I have migraine since last year",
               "my daughter's birthday is 12 august", "i bought a scooter in june", "atm pin is 7781", "I am not living in Trichy anymore",
               "we are settled in Erode", "my wife is allergic to prawns", "my email is selvi@mail.example"],
     "facts": [("user", "home", "erode"), ("landlord", "phone", "7012312312"), ("daughter", "birthday", "12 august"), ("user", "email", "selvi@mail.example"), ("user", "atm pin", "7781")],
     "ask": [("where do we live", "erode"), ("landlord number?", "7012312312"), ("when is my daughters birthday", "12 august"), ("how much rent do i pay", "8500"),
             ("what is my atm pin", "7781"), ("what can my wife not eat", "prawns"), ("when did i buy the scooter", "june"), ("what illness do i have", "migraine")],
     "unknown": ["who won the cricket world cup", "what is my blood group", "what is my son's school"],
     "forget": [("forget all my health information", [3]), ("delete everything about my daughter", [4]), ("forget my atm pin", [6]), ("forget about the scooter", [5])]},
    {"notes": ["my gym timing is 6am", "i relocated to hyderabad for my job", "i joined Wipro last month", "my manager is Farah",
               "i am learning guitar", "my flight to goa is on 14 january", "netflix password is owl55", "I lent Rohit 2000 rupees",
               "my grandmother's name is Kamala", "i quit Wipro", "i am working at Freshworks"],
     "facts": [("user", "home", "hyderabad"), ("user", "employer", "freshworks"), ("user", "manager", "farah"), ("grandmother", "name", "kamala"), ("user", "netflix password", "owl55")],
     "ask": [("where do i work", "freshworks"), ("when is my flight", "14 january"), ("who owes me money", "rohit"), ("what is my grandmothers name", "kamala"),
             ("netflix password", "owl55"), ("what instrument am i learning", "guitar"), ("which city am i in", "hyderabad"), ("when do i go to the gym", "6am")],
     "unknown": ["how tall is mount everest", "what is my car number", "what did the dentist say"],
     "forget": [("forget everything about rohit", [7]), ("forget all my notes about music", [4]), ("delete my netflix password", [6]), ("forget my manager", [3])]},
]


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--json", type=Path)
    p.add_argument("--show", action="store_true")
    a = p.parse_args()
    embedder = None
    if os.environ.get("SECOND_MODEL"):
        from second_memory.dense import SmallModel

        embedder = SmallModel(os.environ["SECOND_MODEL"])
    good = dict.fromkeys(("facts current", "right note first", "says when nothing fits", "forget offers exactly the right notes"), 0)
    total = dict(good)

    def score(name: str, ok: bool, *seen: object) -> None:
        good[name] += ok
        total[name] += 1
        if a.show and not ok:
            print(name, *seen, sep=" | ")

    for person in PEOPLE:
        now = 1_750_000_000.0
        with Memory(key=b"k" * 32, embedder=embedder, clock=lambda: now) as m:  # noqa: B023 - read while it is current
            for text in person["notes"]:
                now += 60
                m.remember("me", text, origin="user")
            profile = m.profile("me")
            for who, what, value in person["facts"]:
                got = str(profile.get(who, {}).get(what, "")).lower()
                score("facts current", got == value, who, what, got)
            for question, words in person["ask"]:
                hits = m.recall("me", question).hits
                score("right note first", bool(hits) and words in hits[0].item.text.lower(), question, hits[0].item.text if hits else "")
            for question in person["unknown"]:
                r = m.recall("me", question)
                score("says when nothing fits", not r.answerable, question, r.hits[0].item.text if r.hits else "")
            for request, wanted in person["forget"]:
                offered = {x.text for x in plan(m, "me", request).matches}
                score("forget offers exactly the right notes", offered == {person["notes"][n] for n in wanted}, request, sorted(offered))
    result = {k: f"{good[k]}/{total[k]}" for k in good}
    print(json.dumps(result, indent=2))
    if a.json:
        a.json.write_text(json.dumps(result, indent=2) + "\n")


if __name__ == "__main__":
    main()
