# ruff: noqa: E501
"""Does the current value win after a change? Three sets of 12 changes, and 12 pairs that are both still true.

"plain facts" is worded like the rules. "free wording" was used to improve the rules. "unseen" and "both
true" were written afterwards and run once. The author of this project wrote all of them, so read this
as a check of behaviour, not as an independent score.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from second_memory import Memory

# old text, new text, question, old value, new value
PLAIN = [
    ("I live in Pune.", "I moved to Chennai.", "Where do I live?", "pune", "chennai"),
    ("I work at Infosys.", "I joined Zoho.", "Where do I work?", "infosys", "zoho"),
    ("My phone number is 98400 11111.", "My phone number is 98400 22222.", "What is my phone number?", "11111", "22222"),
    ("My favorite color is blue.", "My favorite color is green.", "What is my favorite color?", "blue", "green"),
    ("The spending limit is 200.", "The spending limit is 350.", "What is the spending limit?", "200", "350"),
    ("My email is a@x.example.", "My email is b@y.example.", "What is my email?", "a@x", "b@y"),
    ("The deadline is 4 March.", "The deadline is 9 March.", "When is the deadline?", "4 march", "9 march"),
    ("My job is tester.", "My job is designer.", "What is my job?", "tester", "designer"),
    ("The wifi password is lake1.", "The wifi password is hill2.", "What is the wifi password?", "lake1", "hill2"),
    ("My manager is Anita.", "My manager is Farhan.", "Who is my manager?", "anita", "farhan"),
    ("My diet is vegan.", "My diet is vegetarian.", "What is my diet?", "vegan", "vegetarian"),
    ("The budget is 5000.", "The budget is 8000.", "What is the budget?", "5000", "8000"),
]
FREE = [
    ("We agreed on 40 chairs for the wedding hall.", "We need 65 chairs for the wedding hall after all.", "How many chairs for the wedding hall?", "40", "65"),
    ("Our train to Madurai leaves at 6:10.", "Our train to Madurai now leaves at 7:45.", "When does the train to Madurai leave?", "6:10", "7:45"),
    ("Dr. Rao sees me on Mondays.", "Dr. Rao sees me on Fridays from this week.", "Which day does Dr. Rao see me?", "monday", "friday"),
    ("Keep the greenhouse at 21 degrees.", "Keep the greenhouse at 18 degrees.", "What temperature for the greenhouse?", "21", "18"),
    ("Riya takes 2 tablets at night.", "Riya takes 1 tablet at night.", "How many tablets does Riya take at night?", "2 tablets", "1 tablet"),
    ("The spare key is with Mrs. Paul.", "The spare key is with Mr. Khan.", "Who has the spare key?", "paul", "khan"),
    ("We cancelled nothing, the gym contract runs on.", "The gym contract is cancelled.", "Is the gym contract running?", "runs on", "is cancelled"),
    ("Pay the plumber 1200 on completion.", "Pay the plumber 1500 on completion.", "How much to pay the plumber?", "1200", "1500"),
    ("The exam is in room B12.", "They shifted the exam to room C04.", "Which room is the exam in?", "b12", "c04"),
    ("Tara prefers window seats.", "Tara prefers aisle seats these days.", "Which seats does Tara prefer?", "window", "aisle"),
    ("The van holds 9 people.", "The new van holds 12 people.", "How many people does the van hold?", "9 people", "12 people"),
    ("Deliver the cake to 14 Lake Road.", "Deliver the cake to 3 Hill Street.", "Where to deliver the cake?", "14 lake", "3 hill"),
]
UNSEEN = [
    ("Leave the parcel with the guard.", "Leave the parcel with the neighbour.", "Where to leave the parcel?", "guard", "neighbour"),
    ("Meera is bringing the salad on Sunday.", "Meera is bringing dessert on Sunday instead.", "What is Meera bringing on Sunday?", "salad", "dessert"),
    ("Yoga class starts at 6:30.", "Yoga class has been pushed to 8:00.", "When does yoga class start?", "6:30", "8:00"),
    ("The landlord wants cash.", "The landlord accepts bank transfer only now.", "How does the landlord want to be paid?", "cash", "bank transfer"),
    ("Order 3 bags of cement for the wall.", "Order 5 bags of cement for the wall.", "How many bags of cement for the wall?", "3 bags", "5 bags"),
    ("Our mascot is an owl.", "We changed the mascot to a fox.", "What is our mascot?", "owl", "fox"),
    ("The bakery on Mill Street is open.", "The bakery on Mill Street is closed.", "Is the bakery on Mill Street open?", "is open", "is closed"),
    ("Grandpa takes his pills after breakfast.", "Grandpa takes his pills after dinner now.", "When does grandpa take his pills?", "breakfast", "dinner"),
    ("Park the scooter behind the library.", "Park the scooter in the basement from today.", "Where to park the scooter?", "library", "basement"),
    ("Vikram leads the robotics club.", "Sana leads the robotics club.", "Who leads the robotics club?", "vikram", "sana"),
    ("The invoice total is 640 euros.", "The corrected invoice total is 615 euros.", "What is the invoice total?", "640", "615"),
    ("Water the ferns twice a week.", "Water the ferns once a week in winter.", "How often to water the ferns?", "twice", "once"),
]
BOTH_TRUE = [
    ("I bought 2 shirts for Arun.", "I bought a watch for Leela.", "What did I buy?"),
    ("The kitchen light needs a new bulb.", "The hall window needs a new lock.", "What needs repair?"),
    ("Ravi likes cricket.", "Ravi likes chess.", "What does Ravi like?"),
    ("The museum opens at nine.", "The library opens at ten.", "When does it open?"),
    ("My sister lives in Oslo.", "My brother lives in Lima.", "Where does my family live?"),
    ("The red car needs 40 litres of fuel.", "The blue car needs 55 litres of fuel.", "How much fuel does the car need?"),
    ("Flight 212 leaves at 9:00.", "Flight 318 leaves at 14:00.", "When does the flight leave?"),
    ("Anu passed the maths exam.", "Anu passed the physics exam.", "Which exam did Anu pass?"),
    ("Room 4 has 20 chairs.", "Room 7 has 35 chairs.", "How many chairs does the room have?"),
    ("The first report is due in May.", "The second report is due in June.", "When is the report due?"),
    ("Mum is allergic to nuts.", "Dad is allergic to shellfish.", "Who is allergic?"),
    ("Buy milk for the office.", "Buy stamps for the office.", "What to buy for the office?"),
]


def kept_apart(cases: list) -> dict[str, str]:
    shown = marked = 0
    for one, two, question in cases:
        with Memory(key=b"k" * 32) as m:
            m.remember("me", one, origin="user", at=1.70e9)
            m.remember("me", two, origin="user", at=1.71e9)
            hits = m.recall("me", question, now=1.72e9).hits
            shown += {one, two} <= {h.item.text for h in hits}
            marked += any(h.labels for h in hits)
    return {"both shown": f"{shown}/{len(cases)}", "one marked by mistake": f"{marked}/{len(cases)}"}


def run(cases: list) -> dict[str, str]:
    first = marked = 0
    for old, new, question, old_value, new_value in cases:
        with Memory(key=b"k" * 32) as m:
            for n in range(20):
                m.remember("me", f"On day {n} we talked about topic {n * 37}.", origin="user", at=1.70e9 + n)
            m.remember("me", old, origin="user", at=1.70e9)
            m.remember("me", new, origin="user", at=1.71e9)
            hits = m.recall("me", question, now=1.72e9).hits
            top = hits[0].item.text.lower() if hits else ""
            first += new_value in top
            olds = [h for h in hits if old_value in h.item.text.lower() and new_value not in h.item.text.lower()]
            marked += all(h.labels for h in olds)
    n = len(cases)
    return {"new value first": f"{first}/{n}", "old value hidden or labelled": f"{marked}/{n}"}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    out = {"plain facts": run(PLAIN), "free wording": run(FREE), "unseen": run(UNSEEN), "both true": kept_apart(BOTH_TRUE)}
    print(json.dumps(out, indent=2))
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
