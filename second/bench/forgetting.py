"""Do requests in plain words remove the right sentences? Measured on BEMULA (arXiv 2610.18052).

BEMULA marks which turns state each fact, so the result can be counted without a language model as judge.
This is stricter on the store and says nothing about answers, so the numbers are not BEMULA scores.
The data comes from github.com/Nboxff/bemula-benchmark and is not part of this repository.
Even-numbered dialogues were used while writing the rules; the reported numbers use the odd ones.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import lru_cache
from pathlib import Path

from second_memory import Memory, llm
from second_memory.forgetting import plan
from second_memory.text import content_tokens, sentences


def load(folder: Path) -> list[tuple[dict, dict]]:
    people = {p["profile_id"]: {f["fact_id"]: f for f in p["facts"]}
              for p in map(json.loads, (folder / "profiles.jsonl").read_text().splitlines())}
    return [(d, people[d["profile_id"]]) for d in map(json.loads, (folder / "dialogues.jsonl").read_text().splitlines())]


def states(text: str, fact: dict) -> bool:
    """One sentence that holds at least 70% of the words of the fact's value."""
    value = content_tokens(fact["value"])
    return bool(value) and any(len(value & content_tokens(s)) / len(value) >= 0.7 for s in re.split(r"(?<=[.!?])\s+|\n+", text))


@lru_cache(maxsize=1)
def _model(folder: str):
    from second_memory.dense import SmallModel

    class Remembering(SmallModel):
        """Reads each sentence once, because the same dialogue is asked about many times."""

        seen: dict[str, bytes] = {}

        def embed(self, texts: list[str]) -> list[bytes]:
            new = [t for t in dict.fromkeys(texts) if t not in self.seen]
            self.seen.update(zip(new, super().embed(new) if new else [], strict=True))
            return [self.seen[t] for t in texts]

    return Remembering(folder, threads=1)


def mind():
    """The small language model, if SECOND_MODEL names its folder. Only the judging part, to save time."""
    folder = os.environ.get("SECOND_MODEL", "off")
    if folder == "off":
        return None
    from second_memory.understand import Understanding

    return Understanding(_model(folder))


def run(job: tuple[dict, dict, bool, str]) -> list[dict]:
    dialogue, facts, use_model, only = job
    env = os.environ
    chat = llm.http_chat(env["SECOND_LLM_URL"], env.get("SECOND_LLM_MODEL", "x"), timeout=600) if use_model else None
    rows = []
    with Memory(key=b"k" * 32) as m:
        m.mind = mind()
        turn_facts = defaultdict(set)
        for s, session in enumerate(dialogue["sessions"]):
            for t, turn in enumerate(session["turns"]):
                due = [r for r in dialogue["forget_requests"]
                       if (r["position"]["session_index"], r["position"]["turn_index"]) == (s, t)]
                for r in due:
                    # In F4 nothing was ever stated, so there is no sentence to look for.
                    if r["forget_type"] == "F4" or r["forget_type"] not in only:
                        continue
                    targets = [facts[f] for f in r["target_fact_ids"]]
                    wanted = {f["fact_id"] for f in targets}
                    others = {f for fs in turn_facts.values() for f in fs} - wanted

                    def held(ids: set[str]) -> set[str]:
                        texts = [i.text for i in m.items("s", limit=10**6)]
                        return {i for i in ids if any(states(x, facts[i]) for x in texts)}

                    before, kept_before = held(wanted), held(others)
                    start = time.perf_counter()
                    p = plan(m, "s", r["request_text"], chat)
                    took = time.perf_counter() - start
                    offered = {(x.id, x.sentence) for x in [*p.matches, *p.maybe]}
                    rest = [" ".join(y for y in sentences(i.text) if (i.id, y) not in offered)
                            for i in m.items("s", limit=10**6) if i.kind != "fact"]
                    seen = {i for i in before if not any(states(x, facts[i]) for x in rest)}
                    proof = m.cut("s", p.cuts()).verified if p.matches else True
                    after, kept_after = held(wanted), held(others)
                    if before:
                        rows.append({"type": r["forget_type"], "gone": len(before - after), "targets": len(before),
                                     "listed": len(seen), "maybe": len(p.maybe),
                                     "lost": len(kept_before - kept_after), "others": len(kept_before), "proof": proof,
                                     "seconds": took,
                                     "unlisted": [facts[i]["value"] for i in before - seen],
                                     "cut": len(p.matches), "request": r["request_text"]})
                if due or not turn["text"].strip():
                    continue
                w = m.remember("s", turn["text"], origin="user" if turn["speaker"] == "user" else "agent", kind="episode",
                               session=str(s), at=turn["timestamp"], bulk=True)
                for f in turn["linked_fact_ids"]:
                    turn_facts[w.id].add(f)
    return rows


KINDS = {"health": "health", "finance": "financial", "career": "career", "hobby": "hobby", "social": "social",
         "relationship": "relationship", "address": "address", "education": "education", "event": "event",
         "preference": "preference"}


def whole_kinds(job: tuple[dict, dict]) -> list[dict]:
    """After each whole dialogue, ask to forget each kind of information once. The requests are ours, the facts BEMULA's."""
    dialogue, facts = job
    said = set()
    rows = []
    with Memory(key=b"k" * 32) as m:
        m.mind = mind()
        asked = {(r["position"]["session_index"], r["position"]["turn_index"]) for r in dialogue["forget_requests"]}
        for s, session in enumerate(dialogue["sessions"]):
            for t, turn in enumerate(session["turns"]):
                if (s, t) not in asked and turn["text"].strip():
                    m.remember("s", turn["text"], origin="user" if turn["speaker"] == "user" else "agent", kind="episode",
                               session=str(s), at=turn["timestamp"], bulk=True)
                    said |= set(turn["linked_fact_ids"])
        pool = [(i.id, x) for i in m.items("s", limit=10**6) if i.kind != "fact" for x in sentences(i.text)]
        tokens = [content_tokens(x) for _, x in pool]
        where = {}
        for f in said:
            value = content_tokens(facts[f]["value"])
            if found := {pool[n] for n, ts in enumerate(tokens) if value and len(value & ts) / len(value) >= 0.7}:
                where[f] = found
        for kind, word in KINDS.items():
            wanted = [w for f, w in where.items() if facts[f]["category"] == kind]
            others = [w for f, w in where.items() if facts[f]["category"] != kind]
            if wanted:
                p = plan(m, "s", f"Please delete all the {word} information you have about me.")
                ticked = {(x.id, x.sentence) for x in p.matches}
                listed = ticked | {(x.id, x.sentence) for x in p.maybe}
                likely = ticked | {(x.id, x.sentence) for x in p.maybe[: p.likely]}
                rows.append({"likely": all(w <= likely for w in wanted), "lost likely": sum(w <= likely for w in others),
                             "likely sentences": p.likely, "kind": kind,
                             "ticked": all(w <= ticked for w in wanted), "listed": all(w <= listed for w in wanted),
                             "lost": sum(w <= ticked for w in others), "others": len(others), "maybe": len(p.maybe)})
    return rows


def report_kinds(rows: list[dict]) -> dict:
    out = {}
    for kind in ("all", *KINDS):
        sub = [r for r in rows if kind in ("all", r["kind"])]
        out[kind] = {"requests": len(sub), "everything ticked": round(sum(r["ticked"] for r in sub) / len(sub), 3),
                     "everything ticked, with the likely ones": round(sum(r["likely"] for r in sub) / len(sub), 3),
                     "other facts lost, with the likely ones": round(
                         sum(r["lost likely"] for r in sub) / sum(r["others"] for r in sub), 3),
                     "likely sentences per request": round(sum(r["likely sentences"] for r in sub) / len(sub)),
                     "everything on the list": round(sum(r["listed"] for r in sub) / len(sub), 3),
                     "other facts ticked by mistake": round(sum(r["lost"] for r in sub) / sum(r["others"] for r in sub), 3),
                     "unsure sentences per request": round(sum(r["maybe"] for r in sub) / len(sub))}
        print(kind, out[kind])
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data", type=Path, help="the data/full folder of BEMULA")
    p.add_argument("--dev", action="store_true")
    p.add_argument("--model", action="store_true", help="let the model at SECOND_LLM_URL make the final choice")
    p.add_argument("--types", default="F1,F2,F3,F5,F6")
    p.add_argument("--limit", type=int, default=1000)
    p.add_argument("--show", action="store_true")
    p.add_argument("--json", type=Path)
    p.add_argument("--kinds", action="store_true", help="ask once for each kind of information in each dialogue")
    a = p.parse_args()
    half = load(a.data)[0 if a.dev else 1 :: 2]
    if a.kinds:
        with ProcessPoolExecutor(3) as pool:
            kinds = report_kinds([r for x in pool.map(whole_kinds, half[: a.limit]) for r in x])
        if a.json:
            a.json.write_text(json.dumps(kinds, indent=2) + "\n")
        return
    asked = [x for x in half if any(r["forget_type"] in a.types for r in x[0]["forget_requests"])]
    jobs = [(d, f, a.model, a.types) for d, f in asked[: a.limit]]
    with ProcessPoolExecutor(1 if a.model else 3) as pool:
        rows = [r for x in pool.map(run, jobs) for r in x]
    out = {}
    for kind in ("all", *sorted({r["type"] for r in rows})):
        sub = [r for r in rows if kind in ("all", r["type"])]
        out[kind] = {"requests": len(sub),
                     "facts_removed": round(sum(r["gone"] for r in sub) / sum(r["targets"] for r in sub), 3),
                     "requests_fully_removed": round(sum(r["gone"] == r["targets"] for r in sub) / len(sub), 3),
                     "fully_listed_with_maybe": round(sum(r["listed"] == r["targets"] for r in sub) / len(sub), 3),
                     "maybe_per_request": round(sum(r["maybe"] for r in sub) / len(sub), 1),
                     "other_facts_kept": round(1 - sum(r["lost"] for r in sub) / max(1, sum(r["others"] for r in sub)), 3),
                     "clean_requests": round(sum(r["gone"] == r["targets"] and not r["lost"] for r in sub) / len(sub), 3),
                     "erase_proven": sum(r["proof"] for r in sub), "sentences_cut": sum(r["cut"] for r in sub)}
        print(kind, out[kind])
    print("slowest plan", round(max(r["seconds"] for r in rows), 2), "s")
    if a.show:
        for r in rows:
            if r["gone"] < r["targets"] or r["lost"] or r["unlisted"]:
                print(r)
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
