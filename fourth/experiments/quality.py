"""Study B of PLAN.md: what the privacy costs in quality. python experiments/quality.py health|finance [seeds]"""

import json
import math
import sys
import tempfile
from pathlib import Path

import numpy as np
from run import LINEAR, fit, pooled

from consenttrace.provider import auc, score
from consenttrace.scenario import Run

# Two-sided 95% points of Student's t, for the numbers of seeds used here.
T = {3: 4.303, 5: 2.776, 10: 2.262, 20: 2.093}


def calibration(p, y, groups=10):
    order = np.array_split(np.argsort(p), groups)
    return float(sum(len(i) * abs(p[i].mean() - y[i].mean()) for i in order) / len(y))


def interval(values):
    v = np.array(values)
    half = T[len(v)] * v.std(ddof=1) / math.sqrt(len(v))
    return {"mean": round(float(v.mean()), 4), "low": round(float(v.mean() - half), 4), "high": round(float(v.mean() + half), 4)}


def gap(p, y, groups):
    found = [auc(p[groups == g], y[groups == g]) for g in np.unique(groups)
             if min(y[groups == g].sum(), (1 - y[groups == g]).sum()) >= 10]
    return max(found) - min(found) if len(found) > 1 else None


def one(name, seed):
    with tempfile.TemporaryDirectory() as folder:
        run = Run(folder, name)
        try:
            origin = run.set_up(seed=seed)
            run.coordinator.train()
            c = run.coordinator.contract
            models = [run.coordinator.weights(s, c["training"]["rounds"]) for s in range(c["training"]["shards"])]
            x, y = pooled(run, False)
            x_test, y_test = pooled(run, True)
            feature = next(f["name"] for f in c["features"] if f["name"] in c["fairness"]["groups"] and "values" in f)
            at, groups = 1, None  # the place of this feature's columns, after the constant
            for f in c["features"]:
                width = len(f.get("values", [0]))
                if f["name"] == feature:
                    groups = np.argmax(x_test[:, at:at + width], axis=1)
                at += width
            guesses = {"ours": score(LINEAR, models, x_test), "plain": score(LINEAR, [fit(x, y)], x_test),
                       "constant": np.full(len(y_test), y.mean())}
            return origin, {k: {"auc": float(auc(p, y_test)) if k != "constant" else 0.5, "brier": float(np.mean((p - y_test) ** 2)),
                                "calibration": calibration(p, y_test), "gap": gap(p, y_test, groups) if k != "constant" else 0.0}
                            for k, p in guesses.items()}
        finally:
            run.close()


def main(name, seeds):
    rows = []
    for seed in range(1, seeds + 1):
        origin, found = one(name, seed)
        rows.append(found)
        print(seed, {k: round(v["auc"], 3) for k, v in found.items()}, flush=True)
    out = {"rows": origin, "seeds": seeds, "each seed": rows}
    for model in ("ours", "plain", "constant"):
        out[model] = {m: interval([r[model][m] for r in rows if r[model][m] is not None]) for m in ("auc", "brier", "calibration", "gap")}
    out["ours minus plain"] = {m: interval([r["ours"][m] - r["plain"][m] for r in rows]) for m in ("auc", "brier", "calibration", "gap")}
    out["ours minus constant, brier"] = interval([r["ours"]["brier"] - r["constant"]["brier"] for r in rows])
    out["B1"] = out["ours minus plain"]["auc"]["mean"] >= -0.05
    out["B2"] = out["ours minus constant, brier"]["high"] < 0
    out["B3"] = out["ours minus plain"]["gap"]["mean"] <= 0.02
    (Path(__file__).parent / "results" / f"quality-{name}.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps({k: v for k, v in out.items() if k != "each seed"}, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 20)
