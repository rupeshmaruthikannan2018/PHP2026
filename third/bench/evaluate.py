"""Measure the failure finder on a real language-model agent.

  record    run the agent on practice tickets
  plant     put one wrong decision into runs that passed, so the answer is known
  diagnose  diagnose the natural failures and re-check every claim with fresh replays
  rules     suggest rules from the proven mistakes and prove them by replay
  score     how often an agent passes tickets it has never seen
"""
import argparse
import json
import random
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bench.small_model import SmallModel
from examples import expense_desk, shop_desk
from faultline import Settings, Store, diagnose, record, replay
from faultline.diagnose import model_helper
from faultline.lessons import make_lesson, to_jsonl, training_rows
from faultline.rules import Guarded, Rule, prove, suggest
from faultline.stats import wilson
from faultline.trace import action_key

harness, make_task = shop_desk.harness, shop_desk.make_task  # --desk expense swaps them
UNSEEN = 500_000  # first ticket number that no training step ever touches


def spread(work, items, at_once):
    with ThreadPoolExecutor(at_once) as pool:
        return list(pool.map(work, items))


def passes(run, model, keep, force, count, seed):
    return sum(b.passed for b in spread(
        lambda i: replay(harness, run, model, keep, force, seed * 1000 + i), range(count), count))


def one_retry(run, model, seed):
    """The simple method: retry once from each step and blame the last one a retry fixed."""
    for step in reversed(range(len(run.steps))):
        branch = replay(harness, run, model, step, seed=seed * 100 + step)
        if branch.passed and action_key(branch.steps[step].response) != action_key(run.steps[step].response):
            return step, branch.steps[step].response
    return None


def cmd_record(args, model, store):
    started = time.time()
    runs = spread(lambda i: record(harness, make_task(i), model, seed=i), range(args.start, args.start + args.count), 64)
    store.add(*runs)
    good = sum(r.passed for r in runs)
    return {"runs": len(runs), "passed": good, "mean_steps": sum(len(r.steps) for r in runs) / len(runs),
            "seconds": time.time() - started}


def wrong_decision(run, step, rng):
    """A believable slip: the wrong order, amount, address, tool or outcome."""
    call = run.steps[step].response["tool_calls"][0]["function"]
    name, args = call["name"], json.loads(call["arguments"])
    others = [o for o in run.task["orders"] if o != args.get("order_id")]
    if name == "close_ticket":
        args = {"outcome": rng.choice([o for o in ("done", "partly", "declined") if o != args.get("outcome")])}
    elif name == "refund_order" and rng.random() < 0.5:
        args["amount"] = args["amount"] * 2
    elif name == "change_address" and rng.random() < 0.5:
        args["address"] = "1 " + args["address"].split(" ", 1)[-1]
    elif name == "find_orders" or (name == "get_order" and rng.random() < 0.5):
        order = rng.choice(list(run.task["orders"]))
        name, args = rng.choice([("cancel_order", {"order_id": order}), ("close_ticket", {"outcome": "declined"})])
    else:
        args["order_id"] = rng.choice(others)
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": "call_0", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def cmd_plant(args, model, store):
    rng = random.Random(5)
    base = [store.get(r["id"]) for r in store.list(status="passed", limit=args.count * 4)]
    planted = []
    for n, run in enumerate(base):
        step = rng.randrange(len(run.steps))
        if not run.steps[step].response.get("tool_calls"):
            continue
        broken = replay(harness, run, model, step, force=wrong_decision(run, step, rng), seed=n)
        if not broken.passed:
            broken.source = "recorded"  # it stands for a run that went wrong by itself
            planted.append((broken, step))
        if len(planted) == args.count:
            break
    settings = Settings(workers=16)

    def work(item):
        n, (run, truth) = item
        d = diagnose(harness, run, model, settings, seed=n + 1)
        simple = one_retry(run, model, n + 1)
        return {"truth": truth, "steps": len(run.steps), "found": d.step, "verdict": d.verdict, "replays": d.replays,
                "model_calls": d.model_calls, "one_retry": simple and simple[0]}

    rows = spread(work, list(enumerate(planted)), 5)
    n = len(rows)
    return {"planted": n, "rows": rows,
            "faultline_right": sum(r["found"] == r["truth"] for r in rows),
            "faultline_silent": sum(r["found"] is None for r in rows),
            "faultline_wrong": sum(r["found"] not in (None, r["truth"]) for r in rows),
            "one_retry_right": sum(r["one_retry"] == r["truth"] for r in rows),
            "always_first_right": sum(r["truth"] == 0 for r in rows),
            "always_last_right": sum(r["truth"] == r["steps"] - 1 for r in rows),
            "random_expected": sum(1 / r["steps"] for r in rows),
            "mean_replays": sum(r["replays"] for r in rows) / n,
            "mean_model_calls": sum(r["model_calls"] for r in rows) / n}


def cmd_diagnose(args, model, store):
    ids = [r["id"] for r in store.list(verdict=args.verdict, limit=args.count)]
    helper = model_helper(SmallModel(args.helper, 0.3)) if args.helper else None
    settings, started = Settings(workers=16), time.time()

    def work(item):
        n, run_id = item
        run = store.get(run_id)
        d = diagnose(harness, run, model, settings, helper, seed=n + 1)
        store.save_diagnosis(d)
        row = {"id": run_id, "verdict": d.verdict, "step": d.step, "steps": len(run.steps), "replays": d.replays,
               "model_calls": d.model_calls, "curve": [[c["passes"], c["runs"]] for c in d.curve]}
        if d.confirmed:
            store.save_lesson(make_lesson(run, d.proof))
        if n < args.recheck:
            # Judge both methods' claims with replays neither of them has seen.
            simple = one_retry(run, model, n + 1)
            for name, claim in (("faultline", d.confirmed and (d.step, d.proof.fix)), ("one_retry", simple)):
                if claim:
                    step, fix = claim
                    row[name] = {"step": step, "fixed": passes(run, model, step, fix, 32, 7_000_000 + n),
                                 "kept": passes(run, model, step + 1, None, 32, 8_000_000 + n), "of": 32}
        return row

    rows = spread(work, list(enumerate(ids)), 5)
    counts = {}
    for r in rows:
        counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
    result = {"failures": len(rows), "verdicts": counts, "seconds": time.time() - started, "rows": rows,
              "mean_replays": sum(r["replays"] for r in rows) / len(rows),
              "mean_model_calls": sum(r["model_calls"] for r in rows) / len(rows)}
    for name in ("faultline", "one_retry"):
        claims = [r[name] for r in rows if name in r]
        real = sum((c["fixed"] - c["kept"]) / c["of"] >= settings.min_effect for c in claims)
        result[name] = {"checked_failures": min(len(rows), args.recheck), "claims": len(claims), "held_up": real}
    return result


def cmd_rules(args, model, store):
    everything = [store.get(r["id"]) for r in store.list(limit=10_000)]
    started = time.time()
    found = suggest(store.lessons(), [r for r in everything if r.passed], failed=[r for r in everything if not r.passed],
                    harness=harness)
    proofs = prove(harness, model, found, everything, workers=48)
    return {"seconds": time.time() - started, "proofs": [p.to_dict() for p in proofs]}


def cmd_score(args, model, store):
    if args.rules:
        proofs = json.loads(Path(args.rules).read_text())["proofs"]
        model = Guarded(model, [Rule.from_dict(p["rule"]) for p in proofs if p["accepted"]])
    runs = spread(lambda i: record(harness, make_task(i), model, seed=i), range(UNSEEN + args.start, UNSEEN + args.start + args.count), 64)
    good = sum(r.passed for r in runs)
    return {"tickets": len(runs), "passed": good, "interval": wilson(good, len(runs)),
            "blocked": dict(getattr(model, "blocked", {})),
            "each": [int(r.passed) for r in runs]}


def cmd_export(args, model, store):
    folder = Path(args.db).parent
    lessons = store.lessons()
    (folder / "pairs.jsonl").write_text(to_jsonl(training_rows(lessons, "dpo")))
    rows = []
    for row in store.list(status="passed", limit=10_000):
        last = store.get(row["id"]).steps[-1]
        rows.append({"messages": last.messages + [last.response], "learn": "every decision"})
    (folder / "own_wins.jsonl").write_text(to_jsonl(rows))
    repaired = [{**row, "learn": "every decision"} for row in training_rows(lessons, "repaired")]
    (folder / "wins_and_repaired.jsonl").write_text(to_jsonl(rows + repaired))
    return {"pairs": len(lessons), "own_win_rows": len(rows)}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["record", "plant", "diagnose", "rules", "score", "export"])
    ap.add_argument("--desk", choices=["shop", "expense"], default="shop")
    ap.add_argument("--model")
    ap.add_argument("--db", default="work/bench.db")
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--count", type=int, default=200)
    ap.add_argument("--recheck", type=int, default=0)
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--helper", help="diagnose with this stronger model suggesting better decisions")
    ap.add_argument("--verdict", default="none", help="which failures to diagnose: none (not yet diagnosed), beyond_agent...")
    ap.add_argument("--rules", help="result of the rules step; score with the accepted rules switched on")
    ap.add_argument("--out")
    args = ap.parse_args()
    if args.desk == "expense":
        global harness, make_task
        harness, make_task = expense_desk.harness, expense_desk.make_task
    model = SmallModel(args.model, args.temperature) if args.model else None
    result = globals()[f"cmd_{args.what}"](args, model, Store(args.db))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(result, indent=1))
    print(json.dumps({k: v for k, v in result.items() if k not in ("rows", "each")}, indent=1))


if __name__ == "__main__":
    main()
