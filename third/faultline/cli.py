"""Command line. ``faultline --help`` lists what it does."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import importers, lessons as lessons_mod, rules as rules_mod
from .check import check_setup, compare
from .diagnose import EXPLAIN, Settings, diagnose, model_helper
from .model import ModelError, OpenAIModel
from .replay import CheckError, record
from .store import Store


def load_object(spec: str):
    module, _, name = spec.partition(":")
    if not name:
        raise SystemExit(f"write {spec!r} as module:name")
    sys.path.insert(0, os.getcwd())
    try:
        return getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError) as err:
        raise SystemExit(f"cannot load {spec}: {err}") from None


def extras(args) -> dict:
    out = {}
    for item in args.param or []:
        name, _, value = item.partition("=")
        try:
            out[name] = json.loads(value)
        except ValueError:
            out[name] = value
    return out


def make_model(args):
    """--model is either a model name on --url, or module:object for your own callable."""
    if not args.model:
        raise SystemExit("choose a model with --model")
    if args.url:
        return OpenAIModel(args.url, args.model, args.key_env, args.temperature, args.max_tokens, extra=extras(args))
    model = load_object(args.model)
    return model() if isinstance(model, type) else model


def with_rules(model, path):
    if not path:
        return model
    saved = json.loads(Path(path).read_text(encoding="utf-8"))
    # Used the way they were proven.
    return rules_mod.Guarded(model, [rules_mod.Rule.from_dict(r) for r in saved], explain=any(r.get("explain") for r in saved))


def make_helper(args):
    if not args.helper:
        return None
    return model_helper(OpenAIModel(args.helper_url or args.url, args.helper, args.key_env, 0.2, args.max_tokens, extra=extras(args)))


def load_tasks(args) -> list:
    if Path(args.tasks).exists():
        return [json.loads(line) for line in Path(args.tasks).read_text(encoding="utf-8").splitlines() if line.strip()][:args.count]
    make = load_object(args.tasks)
    return [make(i) for i in range(args.start, args.start + args.count)]


def cmd_check(args) -> int:
    result = check_setup(load_object(args.harness), load_tasks(args), make_model(args))
    for text in result.problems:
        print(f"PROBLEM  {text}")
    for text in result.notes:
        print(f"note     {text}")
    if result.ready:
        print(f"Ready. {sum(r.passed for r in result.runs)} of {len(result.runs)} runs passed, and all of them can be repeated exactly.")
        tokens = f" and {result.tokens_per_failure:,} written tokens" if result.tokens_per_failure else ""
        print(f"Finding the cause of one failure will take roughly {result.calls_per_failure} model calls{tokens}.")
    return 0 if result.ready else 1


def cmd_compare(args) -> int:
    if not (args.to_harness or args.to_model or args.to_url or args.to_rules or args.to_param or args.to_temperature is not None):
        raise SystemExit("say what is new with --to-harness, --to-model, --to-url, --to-rules, --to-param or --to-temperature")
    new = argparse.Namespace(**{**vars(args), "model": args.to_model or args.model, "url": args.to_url or args.url,
                                "param": (args.param or []) + (args.to_param or []),
                                "temperature": args.temperature if args.to_temperature is None else args.to_temperature})
    before = load_object(args.harness), with_rules(make_model(args), args.rules)
    after = load_object(args.to_harness or args.harness), with_rules(make_model(new), args.to_rules or args.rules)
    tasks = load_tasks(args)
    result = compare(before, after, tasks, args.workers, args.seed)
    Store(args.db).add(*result.before, *result.after)
    for name, runs in (("before", result.before), ("after", result.after)):
        low, high = result.interval(runs)
        print(f"{name:7}{sum(r.passed for r in runs)} of {len(runs)} passed (likely between {low:.0%} and {high:.0%})")
    print(f"{len(result.better)} tasks newly pass, {len(result.worse)} newly fail, p = {result.p_value:.2g}")
    for i in result.worse:
        print(f"  newly fails: task {i + 1}, run {result.after[i].id}  {result.after[i].reason}")
    print(result.verdict)
    return 1 if len(result.worse) > len(result.better) and result.p_value <= 0.05 else 0


def cmd_record(args) -> int:
    harness, store = load_object(args.harness), Store(args.db)
    model = with_rules(make_model(args), args.rules)
    tasks = load_tasks(args)

    def one(item):
        number, task = item
        run = record(harness, task, model, seed=args.seed + number)
        store.add(run)  # saved straight away, so an outage later loses nothing
        return run

    with ThreadPoolExecutor(args.workers) as pool:
        runs = list(pool.map(one, enumerate(tasks)))
    print(f"{sum(r.passed for r in runs)} of {len(runs)} runs passed")
    for run in runs:
        if not run.passed:
            print(f"  {run.id}  {run.reason}")
    return 0


def cmd_diagnose(args) -> int:
    harness, model, store = load_object(args.harness), make_model(args), Store(args.db)
    settings = Settings(samples=args.samples, confirm=args.confirm, max_replays=args.max_replays, workers=args.workers)
    ids = args.runs or [r["id"] for r in store.list(verdict="none", limit=args.count)]
    if not ids:
        print("no failed runs are waiting to be diagnosed")
    for run_id in ids:
        run = store.get(run_id)
        if run is None:
            raise SystemExit(f"no run {run_id}")
        if run.passed:
            print(f"{run_id}  passed, nothing to diagnose")
            continue
        result = diagnose(harness, run, model, settings, make_helper(args))
        store.save_diagnosis(result)
        if result.confirmed and args.save:
            store.save_lesson(lessons_mod.make_lesson(run, result.proof))
        print(f"{run_id}  {EXPLAIN[result.verdict]} ({result.replays} replays)")
        if result.detail:
            print(f"    {result.detail}")
        if result.proof:
            p = result.proof
            print(f"    fixed: {p.fixed_passes}/{p.fixed_runs} succeed, unchanged: {p.kept_passes}/{p.kept_runs}")
    return 0


def cmd_guess(args) -> int:
    """For runs that cannot be replayed: a model reads the run and names a step."""
    from .judge import guess
    model, store = make_model(args), Store(args.db)
    for run_id in args.runs:
        run = store.get(run_id)
        if run is None:
            raise SystemExit(f"no run {run_id}")
        step, why = guess(run, model)
        where = "no step named" if step is None else f"step {step + 1}: {why}"
        print(f"{run_id}  {where}  (a guess from reading, not a proof)")
    return 0


def cmd_test(args) -> int:
    harness, model = load_object(args.harness), with_rules(make_model(args), args.rules)
    files = sorted(Path(args.folder).glob("*.json"))
    if not files:
        raise SystemExit(f"no tests in {args.folder}")
    failed = 0
    for path in files:
        result = lessons_mod.run_lesson(json.loads(path.read_text(encoding="utf-8")), harness, model, args.samples, args.workers)
        good = result["passes"] / result["samples"] >= args.need
        failed += not good
        print(f"{'ok  ' if good else 'FAIL'} {path.stem}  {result['passes']}/{result['samples']} succeed, "
              f"old mistake repeated {result['repeated_mistake']} times")
    print(f"{len(files) - failed} of {len(files)} tests passed")
    return 1 if failed else 0


def cmd_patterns(args) -> int:
    found = rules_mod.patterns(Store(args.db).lessons())
    if not found:
        print("no proven failures are saved yet; run `faultline diagnose --save` first")
    for p in found:
        print(f"{p['count']:4}  {p['title']}")
    return 0


def cmd_rules(args) -> int:
    def show(p):
        print(f"{'keep  ' if p.accepted else 'reject'} {p.rule.text}")
        print(f"       replays of failed runs that succeeded: {p.fixed_on}/{p.failures} with it, {p.fixed_off}/{p.failures} by a plain retry. "
              f"replays of passing runs that still pass: {p.kept_on}/{p.passing} with it, {p.kept_off}/{p.passing} without. {p.reason}",
              flush=True)

    proofs = rules_mod.learn(load_object(args.harness), make_model(args), Store(args.db), args.workers, args.limit, args.explain,
                            args.worth, show)
    if not proofs:
        print("the recorded runs do not suggest any rule yet")
    if args.out:
        kept = [{**p.rule.to_dict(), "explain": args.explain} for p in proofs if p.accepted]
        Path(args.out).write_text(json.dumps(kept, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"wrote {len(kept)} rules to {args.out}")
    return 0


def cmd_export(args) -> int:
    lessons = Store(args.db).lessons()
    if args.tests:
        paths = lessons_mod.write_tests(lessons, args.tests)
        print(f"wrote {len(paths)} tests to {args.tests}")
        return 0
    text = lessons_mod.to_jsonl(lessons_mod.training_rows(lessons, args.format))
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8", errors="replace")
        print(f"wrote {len(lessons)} examples to {args.out}")
    else:
        sys.stdout.write(text)
    return 0


def cmd_import(args) -> int:
    store = Store(args.db)
    for name in args.files:
        try:
            runs = importers.load(Path(name).read_text(encoding="utf-8"))
        except (ValueError, KeyError, TypeError, AttributeError) as err:
            raise SystemExit(f"{name} is not a conversation or trace file this can read: {err}") from None
        store.add(*runs)
        print(f"{name}: {len(runs)} runs")
    return 0


def cmd_ui(args) -> int:
    from .server import serve
    harness = load_object(args.harness) if args.harness else None
    model = make_model(args) if args.model else None
    serve(Store(args.db), harness, model, make_helper(args), args.port, args.workers)
    return 0


def cmd_report(args) -> int:
    from .server import static_page
    Path(args.out).write_text(static_page(Store(args.db), args.count), encoding="utf-8", errors="replace")
    print(f"wrote {args.out}")
    return 0


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="faultline", description="Find the decision that broke an AI agent run, and prove it.")
    commands = top.add_subparsers(dest="command", required=True)

    def add(name, run, help_text, model=False):
        p = commands.add_parser(name, help=help_text)
        p.set_defaults(run=run)
        p.add_argument("--db", default="faultline.db", help="where runs are stored")
        if model:
            if name != "guess":
                p.add_argument("--harness", required=name != "ui", help="module:object describing your agent")
            p.add_argument("--model", required=name != "ui", help="model name, or module:object for your own")
            p.add_argument("--url", help="OpenAI-compatible address, for example http://127.0.0.1:8080/v1")
            p.add_argument("--key-env", help="environment variable that holds the API key")
            p.add_argument("--temperature", type=float, default=0.7)
            p.add_argument("--max-tokens", type=int, default=512, help="longest reply")
            p.add_argument("--param", action="append", metavar="NAME=VALUE",
                           help="extra field for the model service, such as reasoning_effort=low; may be repeated")
            p.add_argument("--workers", type=int, default=8)
        return p

    def add_helper(p):
        p.add_argument("--helper", help="stronger model asked for a better decision when the agent finds none")
        p.add_argument("--helper-url")

    def add_tasks(p, count):
        p.add_argument("--tasks", required=True, help="JSON Lines file, or module:function called with a number")
        p.add_argument("--count", type=int, default=count)
        p.add_argument("--start", type=int, default=0)

    p = add("check", cmd_check, "see whether your agent can be replayed, and what a diagnosis will cost", model=True)
    add_tasks(p, 5)

    p = add("compare", cmd_compare, "run two versions of an agent on the same tasks and tell whether the change helped", model=True)
    add_tasks(p, 50)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--rules", help="rules used by both versions, unless --to-rules is given")
    p.add_argument("--to-harness", help="the new agent")
    p.add_argument("--to-model")
    p.add_argument("--to-url")
    p.add_argument("--to-rules")
    p.add_argument("--to-temperature", type=float)
    p.add_argument("--to-param", action="append", metavar="NAME=VALUE")

    p = add("record", cmd_record, "run the agent on tasks and save every run", model=True)
    add_tasks(p, 20)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--rules", help="run with these rules switched on (a file from `faultline rules --out`)")

    p = add("diagnose", cmd_diagnose, "find and prove the breaking step of failed runs", model=True)
    p.add_argument("runs", nargs="*", help="run ids; without any, every failed run not diagnosed yet")
    p.add_argument("--count", type=int, default=100)
    p.add_argument("--samples", type=int, default=Settings.samples)
    p.add_argument("--confirm", type=int, default=Settings.confirm)
    p.add_argument("--max-replays", type=int, default=Settings.max_replays)
    p.add_argument("--save", action="store_true", help="save proven failures as tests and training examples")
    add_helper(p)

    p = add("guess", cmd_guess, "let a model name the step of a run that cannot be replayed", model=True)
    p.add_argument("runs", nargs="+")

    p = add("test", cmd_test, "check that old failures stay fixed", model=True)
    p.add_argument("folder")
    p.add_argument("--samples", type=int, default=10)
    p.add_argument("--need", type=float, default=0.8, help="share of attempts that must succeed")
    p.add_argument("--rules", help="test with these rules switched on")

    add("patterns", cmd_patterns, "group the proven failures by what went wrong")

    p = add("rules", cmd_rules, "learn safety rules from proven failures and prove them by replay", model=True)
    p.add_argument("--limit", type=int, default=60, help="most failed and most passed runs to replay for each rule")
    p.add_argument("--explain", action="store_true",
                   help="tell the model which rule it broke when it is asked again; best for models that were not fine-tuned")
    p.add_argument("--worth", type=float, default=rules_mod.WORTH,
                   help="failed runs a rule must save for every good run it spoils (default %(default)s)")
    p.add_argument("--out", help="write the rules that were kept to this file")

    p = add("export", cmd_export, "write training examples or test files")
    p.add_argument("--format", choices=lessons_mod.FORMATS, default="repaired")
    p.add_argument("--out")
    p.add_argument("--tests", metavar="FOLDER", help="write regression tests here instead")

    p = add("import", cmd_import, "read runs saved by other tools")
    p.add_argument("files", nargs="+")

    p = add("ui", cmd_ui, "open the local web page", model=True)
    p.add_argument("--port", type=int, default=8321)
    add_helper(p)

    p = add("report", cmd_report, "save the page with its data as one HTML file")
    p.add_argument("out")
    p.add_argument("--count", type=int, default=200)
    return top


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # an old Windows console cannot print every character
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        return args.run(args)
    except ModelError as err:
        print(f"The model could not be reached: {err}", file=sys.stderr)
        return 2
    except (CheckError, FileNotFoundError, sqlite3.DatabaseError) as err:
        print(f"Stopped: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
