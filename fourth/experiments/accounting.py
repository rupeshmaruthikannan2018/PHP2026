"""Study A of PLAN.md: our epsilon against three other programs.

    pip install dp-accounting prv-accountant
    pip download --no-deps opacus==1.6.0 && unzip opacus*.whl -d opacus_files     (its RDP file needs no torch)
    python experiments/accounting.py opacus_files
"""

import importlib.util
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dp_accounting  # noqa: E402
from dp_accounting.pld import PLDAccountant  # noqa: E402
from prv_accountant import PRVAccountant  # noqa: E402
from prv_accountant.privacy_random_variables import PoissonSubsampledGaussianMechanism  # noqa: E402

from consenttrace.privacy import epsilon  # noqa: E402

DELTA = 1e-5


def opacus_rdp(folder, q, sigma, steps):
    spec = importlib.util.spec_from_file_location("rdp", Path(folder) / "opacus/accountants/analysis/rdp.py")
    rdp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rdp)
    orders = [1 + x / 10 for x in range(1, 100)] + list(range(12, 64)) + [80, 96, 128, 192, 256]  # its own default, and ours
    return float(rdp.get_privacy_spent(orders=orders, rdp=rdp.compute_rdp(q=q, noise_multiplier=sigma, steps=steps, orders=orders), delta=DELTA)[0])


def main(folder):
    rows = []
    for q in (0.01, 0.1, 0.5):
        for sigma in (1.0, 4.0, 8.0):
            for steps in (60, 500):
                ours = epsilon([(q, sigma, steps)], DELTA)
                prv = PRVAccountant(prvs=[PoissonSubsampledGaussianMechanism(noise_multiplier=sigma, sampling_probability=q)],
                                    max_self_compositions=[steps], eps_error=0.01, delta_error=1e-8)
                low, middle, high = prv.compute_epsilon(DELTA, [steps])
                pld = PLDAccountant()
                pld.compose(dp_accounting.PoissonSampledDpEvent(q, dp_accounting.GaussianDpEvent(sigma)), steps)
                other = opacus_rdp(folder, q, sigma, steps)
                rows.append({"q": q, "noise": sigma, "steps": steps, "ours": ours, "opacus rdp": other,
                             "prv": [float(low), float(middle), float(high)], "pld": float(pld.get_epsilon(DELTA)),
                             "A1": ours >= low, "A2": abs(ours - other) <= 0.01 * other or ours >= other})
                r = rows[-1]
                print(f"q {q:<5} noise {sigma:<4} steps {steps:<4} ours {ours:7.3f}  opacus {other:7.3f}  prv {middle:7.3f}  pld {r['pld']:7.3f}",
                      "" if r["A1"] and r["A2"] else "MISSED", flush=True)
    out = {"rows": rows, "A1": all(r["A1"] for r in rows), "A2": all(r["A2"] for r in rows),
           "within 1% of opacus": sum(abs(r["ours"] - r["opacus rdp"]) <= 0.01 * r["opacus rdp"] for r in rows),
           "ours over the tightest": [min(r["ours"] / r["pld"] for r in rows), max(r["ours"] / r["pld"] for r in rows)]}
    (Path(__file__).parent / "results" / "accounting.json").write_text(json.dumps(out, indent=2) + "\n")
    print({k: v for k, v in out.items() if k != "rows"})


if __name__ == "__main__":
    main(sys.argv[1])
