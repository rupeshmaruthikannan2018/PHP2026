"""How the cost grows: replays against run length, and storage against number of runs."""
import json
import random
import sys
import tempfile
import time
from pathlib import Path

from faultline import Settings, Store, diagnose, record
from tests.toy import Walker, harness


def length_cost():
    rows = []
    for length in (5, 10, 25, 50, 100, 200):
        right = replays = calls = 0
        tries = 10
        for n in range(tries):
            step = random.Random(length * 100 + n).randrange(length)
            run = record(harness, {"length": length}, Walker(at={step: 1.0}))
            d = diagnose(harness, run, Walker(), Settings(workers=1), seed=n + 1)
            right += d.step == step
            replays += d.replays
            calls += d.model_calls
        rows.append({"steps": length, "right": right, "of": tries, "replays": replays / tries, "model_calls": calls / tries})
    return rows


def storage(count):
    with tempfile.TemporaryDirectory() as folder:
        store = Store(Path(folder) / "s.db")
        started = time.time()
        plain = 0
        for start in range(0, count, 200):
            runs = [record(harness, {"length": 12, "id": n}, Walker(slip=0.05), seed=n) for n in range(start, start + 200)]
            if start == 0:
                plain = sum(len(json.dumps(r.to_dict())) for r in runs) / 200
            store.add(*runs)
        write = time.time() - started
        started = time.time()
        for page in range(20):
            store.list(status="failed", limit=50, offset=page * 50)
        listing = (time.time() - started) / 20
        run_id = store.list(limit=1)[0]["id"]
        started = time.time()
        store.get(run_id)
        opening = time.time() - started
        store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size = Path(store.path).stat().st_size
        store.close()
        return {"runs": count, "record_and_save_seconds": write, "list_page_ms": listing * 1000,
                "open_run_ms": opening * 1000, "bytes_per_run": size / count, "bytes_per_run_as_plain_json": plain}


if __name__ == "__main__":
    result = {"length": length_cost(), "storage": storage(20_000)}
    text = json.dumps(result, indent=1)
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(text)
    print(text)
