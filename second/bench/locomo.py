"""Does recall find the turns that hold the answer? Measured on LoCoMo, with no language model.

LoCoMo marks which turns answer each question, so recall@k can be counted exactly. The data is
CC BY-NC 4.0 and is not part of this repository: pass the path of ``locomo10.json``.
Conversations 1-3 were used while choosing settings; the reported numbers use the other seven.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import statistics
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

from second_memory import Memory, Origin
from second_memory import text as tx

KS = (5, 10, 20)
NAMES = {1: "multi-hop", 2: "temporal", 3: "open-domain", 4: "single-hop", 5: "adversarial"}


def when(raw: str) -> float:
    return datetime.strptime(raw, "%I:%M %p on %d %B, %Y").replace(tzinfo=UTC).timestamp()


def run(job: tuple[str, int, str | None]) -> dict:
    path, index, model = job
    conv = json.loads(Path(path).read_text())[index]
    c = conv["conversation"]
    embedder = None
    if model:
        from second_memory.dense import SmallModel

        embedder = SmallModel(model)
    memory = Memory(key=b"benchmark-key-000000000000000000", embedder=embedder)
    turn_of: dict[str, str] = {}
    start = time.perf_counter()
    last = 0.0
    memory.db.execute("PRAGMA synchronous=OFF")
    for n in sorted(int(m[1]) for key in c if (m := re.fullmatch(r"session_(\d+)", key))):
        at = when(c[f"session_{n}_date_time"])
        previous = ""
        for turn in c[f"session_{n}"]:
            said = turn["text"]
            if turn.get("blip_caption"):
                said += f" [shared {turn['blip_caption']}]"
            if said.strip():
                w = memory.remember("s", said, origin=Origin.USER, kind="episode", speaker=turn["speaker"],
                                    session=str(n), at=at, keys=previous)
                turn_of[w.id] = turn["dia_id"]
            previous = turn["text"] if turn["text"].rstrip().endswith("?") else ""
            last = at
    write_ms = (time.perf_counter() - start) * 1000 / max(1, len(turn_of))
    known = set(turn_of.values())
    rows, latency = [], []
    db = memory.db
    for qa in conv["qa"]:
        gold = {g for e in qa.get("evidence", []) for g in re.findall(r"D\d+:\d+", e)} & known
        if not gold:
            continue
        found: dict[str, list[str]] = {}
        terms = [t for t in dict.fromkeys(tx.words(qa["question"])) if t not in tx.STOP]
        match = " OR ".join(f'"{t}"' for t in terms)
        found["BM25 alone"] = [turn_of[r[0]] for r in db.execute(
            "SELECT i.id FROM plain CROSS JOIN items i ON i.seq=plain.rowid WHERE plain MATCH ? ORDER BY bm25(plain) LIMIT 20",
            (match,))] if match and _plain(memory) else []
        t = time.perf_counter()
        r = memory.recall("s", qa["question"], 20, now=last + 86400)
        latency.append((time.perf_counter() - t) * 1000)
        got: list[str] = []
        for h in r.hits:
            for item_id in [h.item.id, *h.item.parents]:
                if item_id in turn_of and turn_of[item_id] not in got:
                    got.append(turn_of[item_id])
        found["Second Memory"] = got
        if embedder:
            ids, *_ = memory._similar("s", qa["question"], "i.space=? AND i.kind='episode'", ["s"], 20)
            found["model alone"] = [turn_of[i] for i in ids]
        rows.append({"category": NAMES[qa["category"]], "conv": index,
                     "hits": {name: {k: len(gold & set(ids[:k])) / len(gold) for k in KS} for name, ids in found.items()}})
    return {"rows": rows, "latency": latency, "write_ms": write_ms, "turns": len(turn_of)}


def _plain(memory: Memory) -> bool:
    """A bare BM25 index over "speaker: text", as a baseline."""
    db = memory.db
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='plain'").fetchone():
        db.execute("CREATE VIRTUAL TABLE plain USING fts5(body, tokenize='porter unicode61')")
        for i in memory.items("s", kind="episode", limit=10**6):
            seq = db.execute("SELECT seq FROM items WHERE id=?", (i.id,)).fetchone()[0]
            db.execute("INSERT INTO plain(rowid, body) VALUES(?,?)", (seq, f"{i.speaker}: {i.text}"))
    return True


def interval(rows: list[dict], a: str, b: str | None, k: int) -> tuple[float, float]:
    """95% bootstrap interval that redraws whole conversations, since questions in one are related."""
    groups: dict[int, list[float]] = {}
    for r in rows:
        groups.setdefault(r["conv"], []).append(r["hits"][a][k] - (r["hits"][b][k] if b else 0))
    rng = random.Random(7)
    sums = [(sum(g), len(g)) for g in groups.values()]
    draws = []
    for _ in range(5000):
        pick = rng.choices(sums, k=len(sums))
        draws.append(sum(p[0] for p in pick) / sum(p[1] for p in pick))
    draws.sort()
    return draws[125], draws[4874]


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("data")
    p.add_argument("--model", help="folder with e5.onnx and e5-tokenizer.json")
    p.add_argument("--dev", action="store_true", help="use the three settings conversations")
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    jobs = [(a.data, i, a.model) for i in (range(3) if a.dev else range(3, 10))]
    with ProcessPoolExecutor(1 if a.model else 4) as pool:
        parts = list(pool.map(run, jobs))
    rows = [r for x in parts for r in x["rows"]]
    names = list(rows[0]["hits"])
    out: dict = {"questions": len(rows), "conversations": len(jobs), "recall": {}, "by_category": {}}
    print(f"{len(rows)} questions, {len(jobs)} conversations")
    for name in names:
        out["recall"][name] = {k: round(statistics.mean(r["hits"][name][k] for r in rows), 4) for k in KS}
        print(f"{name:16}", *(f"R@{k} {v:.3f}" for k, v in out["recall"][name].items()))
    for cat in NAMES.values():
        sub = [r for r in rows if r["category"] == cat]
        out["by_category"][cat] = {n: round(statistics.mean(r["hits"][n][10] for r in sub), 4) for n in names}
        print(f"  {cat:12} n={len(sub):4}", out["by_category"][cat])
    out["gain_at_10_over_bm25"] = {"mean": round(out["recall"]["Second Memory"][10] - out["recall"]["BM25 alone"][10], 4),
                                   "ci95": [round(x, 4) for x in interval(rows, "Second Memory", "BM25 alone", 10)]}
    lat = sorted(x for part in parts for x in part["latency"])
    out["recall_ms"] = {"p50": round(lat[len(lat) // 2], 1), "p95": round(lat[int(len(lat) * 0.95)], 1)}
    out["write_ms"] = round(statistics.mean(x["write_ms"] for x in parts), 2)
    print(out["gain_at_10_over_bm25"], out["recall_ms"], "write", out["write_ms"], "ms")
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
