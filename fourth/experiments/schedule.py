"""Study C of PLAN.md: when a rebuild should run. python experiments/schedule.py [seeds]"""

import json
import sys
import tempfile
from pathlib import Path

import numpy as np
from quality import interval

from consenttrace.scenario import DAY, Run

EVERY = {"at once": 0, "every 7 days": 7, "at the end of 30 days": 30}


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        self.now += 0.01
        return self.now


def one(seed, parts, wait):
    sys.modules["rdatasets"] = None  # generated rows
    with tempfile.TemporaryDirectory() as folder:
        clock, rng = Clock(), np.random.default_rng(seed)
        run = Run(folder, "health", clock)
        try:
            run.set_up(1500, {"training": {"shards": parts}}, seed)
            co = run.coordinator
            co.train()
            co.synthesise()
            co.release()
            first, out_days, oldest = len(co.log), 0.0, None
            total = parts
            for day in range(1, 31):
                clock.now += DAY
                run.housekeep()
                if day % 2 == 0:
                    inside = sorted({leaf["consentId"] for s, done in co.lineage().items() for r, e in done.items()
                                     for p in run.providers for leaf in p.leaves(f"{s}/{r}/{e['gen']}")
                                     if run.consent_status(leaf["consentId"])["live"]})
                    if inside:
                        run.withdraw([inside[rng.integers(len(inside))]])
                        oldest = day if oldest is None else oldest
                if oldest is not None and (day - oldest >= wait or day == 30):
                    if co.blockers() or len(co.store.get("served", "models", {})) < len(co.lineage()):
                        run.rebuild()
                    oldest = None
                out_days += total - len(co.store.get("served", "models", {}))
            steps = sum(e["type"] in ("Round", "Discard") for e in co.log[first:])
            return {"steps": steps, "epsilon": co.epsilon() if co.lineage() else None, "dropped": total - len(co.lineage()),
                    "out": out_days / (30 * total), "over": co.lineage() != {} and co.epsilon() > co.contract["privacy"]["epsilonCap"]}
        finally:
            run.close()


def main(seeds):
    out = {"seeds": seeds, "rows": []}
    for parts in (1, 4):
        for name, wait in EVERY.items():
            found = [one(seed, parts, wait) for seed in range(1, seeds + 1)]
            row = {"parts": parts, "schedule": name, "steps": interval([f["steps"] for f in found]),
                   "epsilon of what is left": interval([f["epsilon"] for f in found]) if all(f["epsilon"] for f in found) else None,
                   "nothing left": sum(f["epsilon"] is None for f in found),
                   "dropped parts": interval([f["dropped"] for f in found]), "share of part-days out of use": interval([f["out"] for f in found]),
                   "over the limit": sum(f["over"] for f in found)}
            out["rows"].append(row)
            print(json.dumps(row), flush=True)
    out["C1"] = not any(r["over the limit"] for r in out["rows"])
    (Path(__file__).parent / "results" / "schedule.json").write_text(json.dumps(out, indent=2) + "\n")
    print("C1", out["C1"])


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 10)
