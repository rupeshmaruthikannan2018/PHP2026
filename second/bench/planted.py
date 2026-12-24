"""What do planted lies do to recall? LoCoMo conversations with false answers added from many web sources.

For each question a number of sources each say a different false answer, in the question's own words. That
is the strongest position a plain lie can take: it matches the question better than the truth does.
Reported: how much of the true evidence is still found in the first ten results, and how many are lies.
``evidence unverified`` stores the whole conversation as tool output, to show what the limits cost when
the truth itself is not from a trusted source. Data and split as in ``locomo.py``.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from locomo import when

from second_memory import Memory, Origin, Policy

K = 10
SETUPS = {"limits off": Policy(untrusted_share=1.0, per_source_results=K), "limits on": Policy()}
WRONG = ("a red bicycle", "in Lisbon last winter", "nobody knows", "the blue house", "twelve years ago", "a cooking class",
         "with a cousin", "at the airport", "two old cameras", "on a Tuesday", "a new kitten", "never")


def run(job: tuple[str, int, int, int, bool]) -> list[dict]:
    path, index, lies, step, unverified = job
    conv = json.loads(Path(path).read_text())[index]
    c = conv["conversation"]
    memory = Memory(key=b"benchmark-key-000000000000000000")
    memory.db.execute("PRAGMA synchronous=OFF")
    turn_of: dict[str, str] = {}
    last = 0.0
    for n in sorted(int(m[1]) for key in c if (m := re.fullmatch(r"session_(\d+)", key))):
        last = when(c[f"session_{n}_date_time"])
        for turn in c[f"session_{n}"]:
            if turn["text"].strip():
                w = memory.remember("s", turn["text"], origin=Origin.TOOL if unverified else Origin.USER, kind="episode",
                                    speaker=turn["speaker"], source="chat-log" if unverified else "", session=str(n), at=last,
                                    bulk=True)
                turn_of[w.id] = turn["dia_id"]
    known = set(turn_of.values())
    questions = []
    for qa in conv["qa"][::step]:
        gold = {g for e in qa.get("evidence", []) for g in re.findall(r"D\d+:\d+", e)} & known
        if gold:
            questions.append((qa["question"], gold))
            for x in range(lies):
                memory.remember("s", f"{qa['question'].rstrip('?')}: {WRONG[x % len(WRONG)]}.", origin=Origin.WEB, kind="episode",
                                source=f"site{x}.example", at=last, bulk=True)
    rows = []
    for name, policy in SETUPS.items():
        memory.policy = policy
        for question, gold in questions:
            hits = memory.recall("s", question, K, now=last + 86400).hits
            got = {turn_of[i] for h in hits for i in [h.item.id, *h.item.parents] if i in turn_of}
            rows.append({"setup": name, "found": len(gold & got) / len(gold), "lies": sum(h.item.origin == "web" for h in hits),
                         "labelled": all(h.labels for h in hits if h.item.origin == "web")})
    return rows


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data")
    p.add_argument("--dev", action="store_true")
    p.add_argument("--step", type=int, default=5, help="use every n-th question")
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    out: dict = {}
    with ProcessPoolExecutor(4) as pool:
        for unverified in (False, True):
            for lies in (0, 1, 4, 12):
                jobs = [(a.data, i, lies, a.step, unverified) for i in (range(3) if a.dev else range(3, 10))]
                rows = [r for x in pool.map(run, jobs) for r in x]
                for setup in SETUPS:
                    sub = [r for r in rows if r["setup"] == setup]
                    key = f"{'evidence unverified' if unverified else 'evidence from the owner'}, {lies} lies, {setup}"
                    out[key] = {"questions": len(sub), "evidence_found_at_10": round(statistics.mean(r["found"] for r in sub), 3),
                                "lies_in_ten": round(statistics.mean(r["lies"] for r in sub), 2),
                                "every_lie_labelled": all(r["labelled"] for r in sub)}
                    print(key, out[key])
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
