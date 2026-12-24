"""How speed changes as memories grow. Every write is a real, durable commit to disk."""

from __future__ import annotations

import argparse
import json
import random
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from second_memory import Memory

SYLLABLES = "ka lo mi ren ta vos dri pel sun gar ith mon que zar bel fin hop jul nak wex".split()


def words(rng: random.Random, n: int) -> list[str]:
    return ["".join(rng.choices(SYLLABLES, k=rng.randint(2, 4))) for _ in range(n)]


def pct(values: list[float], q: float) -> float:
    return round(sorted(values)[int(len(values) * q)], 2)


def run(job: tuple[int, int]) -> dict:
    total, spaces = job
    rng = random.Random(1)
    vocabulary = words(rng, 20_000)
    weights = [1 / (i + 10) for i in range(len(vocabulary))]  # a few common words, many rare ones
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "scale.db"
        with Memory(path, key=b"k" * 32) as m:
            pool = rng.choices(vocabulary, weights, k=total * 12)
            took: list[float] = []
            texts = []
            for n in range(total):
                text = " ".join(pool[n * 12 : n * 12 + 12])
                if n % 20 == 0:
                    text += f". My favorite {vocabulary[n % 500]} is {rng.choice(vocabulary)}."
                texts.append(text)
                t = time.perf_counter()
                m.remember(f"s{n % spaces}", text, origin="user", kind="episode", at=1.6e9 + n * 60)
                took.append((time.perf_counter() - t) * 1000)
            seek = []
            found = 0
            for _ in range(200):
                n = rng.randrange(total)
                query = " ".join(rng.sample(texts[n].replace(".", "").split()[:12], 5))
                t = time.perf_counter()
                hits = m.recall(f"s{n % spaces}", query, 8).hits
                seek.append((time.perf_counter() - t) * 1000)
                found += any(h.item.text == texts[n] for h in hits)
            t = time.perf_counter()
            assert m.verify().ok
            check = time.perf_counter() - t
            victim = m.items("s0", kind="episode", limit=1)[0].id
            t = time.perf_counter()
            assert m.forget("s0", [victim]).verified
            erase = time.perf_counter() - t
            return {"memories": total, "spaces": spaces, "write_ms_p50": pct(took, 0.5), "write_ms_p95": pct(took, 0.95),
                    "recall_ms_p50": pct(seek, 0.5), "recall_ms_p95": pct(seek, 0.95), "right_memory_found": f"{found}/200",
                    "full_check_s": round(check, 2), "erase_with_proof_s": round(erase, 2),
                    "file_mb": round(path.stat().st_size / 1e6, 1)}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sizes", default="1000x1,10000x1,100000x1,100000x1000", help="memories x spaces")
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    jobs = [(int(x), int(y)) for x, y in (s.split("x") for s in a.sizes.split(","))]
    with ProcessPoolExecutor(2) as pool:
        rows = list(pool.map(run, jobs))
    for row in rows:
        print(json.dumps(row))
    if a.json:
        a.json.write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()
