"""How often are the hints right? Measured on jobs whose true needs are known.

    python tools/eval_advice.py [--cases 400]                                       the fixed rule alone, seconds
    python tools/eval_advice.py --url http://localhost:11434/v1 --model NAME        and what a model adds to it

The jobs come from trimguard/exam.py, which says how they are made. As in the tool, the model is only
asked about what the rule did not pick.
"""
import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from trimguard import advice  # noqa: E402
from trimguard.exam import cases  # noqa: E402
from trimguard.kin import kin, near  # noqa: E402


def score(name, rows):
    hit, picked, right = (sum(x[i] for x in rows) for i in range(3))
    print(f"{name:8} right {hit:3} of {picked:3} picked ({hit / picked if picked else 0:.0%}), "
          f"found {hit / right:.0%} of what the jobs need")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="")
    p.add_argument("--model", default="local")
    p.add_argument("--cases", type=int, default=24)
    p.add_argument("--seed", type=int, default=1)  # the tool's own exam uses another one
    p.add_argument("--workers", type=int, default=1)
    args = p.parse_args()
    made = cases(args.cases, args.seed)
    count = lambda picks, right: (len(set(picks) & right), len(set(picks)), len(right))
    total = sum(len(x[2]) for x in made)
    print(f"{len(made)} jobs, {total} removed permissions, chance is {sum(len(x[3]) for x in made) / total:.0%}")
    score("rule", [count(kin(u, li), ok) for _, u, li, ok in made])
    if args.url:
        url = args.url.rstrip("/") + "/chat/completions"
        rest = [(u, near(u, li), ok) for _, u, li, ok in made]
        left = sum(len(li) for _, li, _ in rest)
        print(f"of the {left} it is asked about, chance is {sum(len(set(li) & ok) for _, li, ok in rest) / left:.0%}")
        with ThreadPoolExecutor(args.workers) as pool:
            got = list(pool.map(lambda x: advice.pick(x[0], x[1], url, args.model,
                                                      os.environ.get("TRIMGUARD_AI_KEY", "")) if x[1] else [], rest))
        score("model", [count(g or [], x[3]) for g, x in zip(got, made)])
        score("together", [count({*(g or []), *kin(x[1], x[2])}, x[3]) for g, x in zip(got, made)])
        print(f"{sum(g is None for g in got)} answers broke the rules and were thrown away")


if __name__ == "__main__":
    main()
