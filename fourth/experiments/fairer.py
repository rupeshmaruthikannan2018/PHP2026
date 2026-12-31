"""Study B2 of PLAN.md: does a smaller learning rate close the lender's gap between groups? python experiments/fairer.py"""

import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import quality

from consenttrace.scenario import Run

quality.T[40] = 2.023
SEEDS = range(201, 241)


def one(job):
    rate, seed = job
    plain = Run.set_up

    def set_up(self, *args, **kwargs):
        return plain(self, *args, overrides={"training": {"learningRate": rate}}, **kwargs)
    Run.set_up = set_up
    try:
        return quality.one("finance", seed)[1]
    finally:
        Run.set_up = plain


def main():
    out = {"seeds": [SEEDS[0], SEEDS[-1]]}
    with ProcessPoolExecutor() as pool:
        for rate in (2.0, 1.0):
            rows = list(pool.map(one, [(rate, s) for s in SEEDS]))
            measures = ("auc", "brier", "calibration", "gap")
            out[str(rate)] = {
                "ours": {m: quality.interval([r["ours"][m] for r in rows]) for m in measures},
                "ours minus plain": {m: quality.interval([r["ours"][m] - r["plain"][m] for r in rows]) for m in measures}}
    new, old = out["1.0"], out["2.0"]
    out["change it"] = (new["ours minus plain"]["gap"]["mean"] <= 0.02
                        and new["ours"]["auc"]["mean"] >= old["ours"]["auc"]["mean"] - 0.01)
    (Path(__file__).parent / "results" / "fairer.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    sys.exit(main())
