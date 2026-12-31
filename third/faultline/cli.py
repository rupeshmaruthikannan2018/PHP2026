"""Command line. ``faultline --help`` lists what it does."""
from __future__ import annotations

import argparse
import contextlib
import difflib
import importlib
import json
import os
import signal
import sqlite3
import sys
import tempfile
import textwrap
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import bundle, datasets, importers, judge, lessons as lessons_mod, reports, rulebook, rules as rules_mod, setup
from .check import Reworded, check_setup, compare
from .diagnose import EXPLAIN, Settings, diagnose, model_helper
from .model import ModelError, OpenAIModel
from .program import Program, stop_all
from .replay import CheckError, record
from .store import Store
from .stats import wilson
from .trace import FAILED, PASSED, UNJUDGED, describe, mark


GUIDE = """Faultline finds the decision that broke an AI agent run, and proves it.

New here?
  faultline demo                 see everything work in your browser: no model, key or setup needed
  faultline listen --url ADDRESS record an agent you already have, without changing its code
  faultline init --program "COMMAND {task}" --tasks FILE     prove causes for it too: any program, in any language
  faultline init                 or write the agent as a Python function, starting from an example
  faultline check                can your agent be replayed, and what will it cost?

Then, in this order:
  faultline record               run the agent on tasks and save every run
  faultline diagnose --save      find and prove the step that broke each failed run
  faultline ui                   look at the results in the browser
  faultline rules --out rules.json                learn rules that stop the mistakes
  faultline compare --to-rules rules.json         see whether they help on new tasks

faultline --help lists every command, faultline COMMAND --help explains one."""


def next_step(*lines: str) -> None:
    print("\nNext:  " + "\n       ".join(lines))


class Progress:
    """A counter on the error stream, shown only to a person watching a terminal."""

    def __init__(self, what: str, total: int):
        self.what, self.total, self.done = what, total, 0
        self.shown = sys.stderr.isatty()
        self._lock = threading.Lock()
        self.step(0)

    def step(self, n: int = 1) -> None:
        with self._lock:
            self.done += n
            if self.shown:
                print(f"\r{self.what} {self.done} of {self.total}", end="", file=sys.stderr, flush=True)

    def clear(self) -> None:
        if self.shown:
            print("\r\033[K", end="", file=sys.stderr, flush=True)


def load_object(spec: str):
    module, _, name = spec.partition(":")
    if not name:
        raise SystemExit(f"write {spec!r} as module:name")
    sys.path.insert(0, os.getcwd())
    try:
        return getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError) as err:
        raise SystemExit(f"cannot load {spec}: {err}") from None


def load_harness(args, program: str | None = None):
    """The agent: --program is any command, --harness is an object written for Faultline."""
    program = program or args.program
    if not program:
        if not args.harness:
            raise SystemExit("say which agent with --program COMMAND or --harness module:name, or save it with `faultline init`")
        return load_object(args.harness)
    env = dict(item.partition("=")[::2] for item in args.env or [])
    return Program(program, args.folder, args.check, args.name or "", args.irreversible or (), args.ignore or (), args.keep or (), args.skip or (),
                   env, args.timeout, args.url, args.key_env, isolation=args.isolation, readable=args.readable or (),
                   services=services(args.service), pass_env=args.pass_env or ())


def services(items) -> dict[str, int]:
    """"python fake_api.py=9000": a command, and the port it answers on."""
    out = {}
    for item in items or []:
        command, _, port = item.rpartition("=")
        if not command or not port.isdigit():
            raise SystemExit(f'write the service {item!r} as COMMAND=PORT, such as "python fake_api.py=9000"')
        out[command] = int(port)
    return out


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
        raise SystemExit("choose a model with --model, or save one with `faultline init`")
    if args.url:
        return OpenAIModel(args.url, args.model, args.key_env, args.temperature, args.max_tokens, extra=extras(args))
    model = load_object(args.model)
    return model() if isinstance(model, type) else model


def load_rules(path, store: Store | None = None, model: str = "") -> tuple[list, bool]:
    """Rules from a file, or the approved ones, and whether they were proven with the model being told what it broke."""
    if path == "approved":
        book = rulebook.in_use(store, model)
        return rulebook.rules_of(book), book["explain"]
    saved = json.loads(Path(path).read_text(encoding="utf-8")) if path else []
    return [rules_mod.Rule.from_dict(r) for r in saved], any(r.get("explain") for r in saved)


def with_rules(model, path, store: Store | None = None):
    if not path:
        return model
    rules, explain = load_rules(path, store, getattr(model, "name", ""))
    look = None
    if path == "approved":
        book = store.approved_rulebook()

        def look(tools):
            if changed := rulebook.changed_tools(book, tools):
                print(f"note: these tools changed since the rules in use were learned: {', '.join(changed)}. Try the rules again with "
                      f"`faultline rulebook try {book['number']}`", file=sys.stderr)
    return rules_mod.Guarded(model, rules, explain=explain, look=look)


def make_helper(args):
    if not args.helper:
        return None
    return model_helper(OpenAIModel(args.helper_url or args.url, args.helper, args.key_env, 0.2, args.max_tokens, extra=extras(args)))


def load_tasks(args, for_test: bool = False) -> list:
    if args.tasks.startswith("dataset:"):
        tasks, which = datasets.read(Store(args.db), args.tasks.removeprefix("dataset:"), for_test)
        print(f"Tasks: {which}, {len(tasks)} of them" + (f". The first {args.count} are used; --count sets how many" if len(tasks) > args.count else ""))
        return tasks[args.start:args.start + args.count]
    if Path(args.tasks).exists():
        return [json.loads(line) for line in Path(args.tasks).read_text(encoding="utf-8").splitlines() if line.strip()][:args.count]
    if ":" not in args.tasks:
        raise SystemExit(f"there is no file {args.tasks}. It should hold one task per line, such as "
                         '{"question": "How many customers live in Sweden?", "answer": 5}')
    make = load_object(args.tasks)
    return [make(i) for i in range(args.start, args.start + args.count)]


def save_price(args, store: Store, model, text: str | None = None) -> None:
    text = text or args.price
    if text and model is not None:
        store.set_price(getattr(model, "name", ""), setup.price(text))


def summarise(path: str | None, text: str) -> None:
    """Add to a file, as GitHub's $GITHUB_STEP_SUMMARY wants it."""
    if path:
        with open(path, "a", encoding="utf-8", errors="replace") as out:
            out.write(text)


def machine(args, result) -> None:
    """With --json the text for people goes to the error stream, and this alone is the output."""
    if args.json:
        json.dump(result, args.json_to, ensure_ascii=False, indent=1, default=str)
        args.json_to.write("\n")


def cmd_listen(args) -> int:
    from .listen import Sampled, listen
    from .redact import Redactor
    if not 0 < args.sample <= 1:
        raise SystemExit("--sample is a share between 0 and 1, such as 0.1")
    store = Store(args.db)
    if args.keep_days:
        store.prune(args.keep_days)
    listen(Sampled(store, args.sample, Redactor(args.hide or ()) if args.redact or args.hide else None), args.url, args.port, args.name, *load_rules(args.rules, store, args.for_model or ""))
    return 0


def cmd_mcp(args) -> int:
    from .assistant import serve
    able = args.model and (args.harness or args.program)
    if args.allow_replays and not able:
        raise SystemExit("replays need an agent and a model; `faultline init` saves both")
    if able and not args.allow_replays:
        print("Only looking at runs. Add --allow-replays to let the assistant run the agent and spend model calls.", file=sys.stderr)
    harness, model = (load_harness(args), make_model(args)) if args.allow_replays else (None, None)
    serve(Store(args.db), harness, model, make_helper(args) if args.allow_replays else None, args.workers, max_calls=args.max_calls)
    return 0


def cmd_judge(args) -> int:
    model, store = make_model(args), Store(args.db)
    rubric = Path(args.rubric).read_text(encoding="utf-8").strip() if Path(args.rubric).is_file() else args.rubric

    def judged(ids: list[str], what: str) -> list[tuple[bool | None, str]]:
        progress = Progress(what, len(ids))

        def one(run_id):
            result = judge.judge_run(store.get(run_id), model, rubric, args.votes)
            progress.step()
            return result

        with ThreadPoolExecutor(args.workers) as pool:
            out = list(pool.map(one, ids))
        progress.clear()
        return out

    known = store.known(args.measure)
    said = [(truth, ok) for (_, truth), (ok, _) in zip(known, judged([i for i, _ in known], "Measuring the judge on run")) if ok is not None]
    if said:
        a = judge.agreement(said)
        print(f"On {a['runs']} runs with a known outcome the judge was right {a['same']} times "
              f"(let {a['missed']} bad runs pass, rejected {a['false_alarms']} good ones; agreement beyond luck {a['kappa']:.2f}, 1 is perfect).")
    enough = min(sum(t for t, _ in said), sum(not t for t, _ in said)) >= 5
    if enough and a["kappa"] < args.need and not args.anyway:
        print(f"That is below {args.need:g}, so nothing was judged. Make the rule clearer, use a stronger model, or add --anyway.")
        return 1
    if not enough:
        print("How good this judge is cannot be told yet: mark at least 5 good and 5 bad runs yourself in `faultline ui`.")
    ids = args.runs or [r["id"] for r in store.list(status=UNJUDGED, limit=args.count)]
    if not ids:
        print("No run is waiting for a judgement.")
        return 0
    if missing := [i for i in ids if store.get(i) is None]:
        raise SystemExit(f"no run {missing[0]}")
    results = judged(ids, "Judging run")
    for run_id, (ok, why) in zip(ids, results):
        if ok is not None:
            store.judgement(run_id, PASSED if ok else FAILED, why)
        print(f"{run_id}  {'no answer' if ok is None else 'passed' if ok else 'failed'}  {why}")
    print(f"{sum(ok is True for ok, _ in results)} passed, {sum(ok is False for ok, _ in results)} failed")
    next_step("faultline ui           shows them; your own mark on a run always wins over the judge")
    return 0


def cmd_overview(args) -> int:
    view = Store(args.db).overview()
    if not view["runs"]:
        print("no runs are recorded yet")
    for a in view["agents"]:
        print(f"{a['agent'] or 'agent'} on {a['model'] or 'unknown model'}: {a['runs']} runs")
        if a["judged"]:
            print(f"  passed       {a['passed']} of {a['judged']} (likely between {a['likely'][0]:.0%} and {a['likely'][1]:.0%})")
        if a["repeated"]:
            print(f"  repeated     {a['repeated']} tasks: {a['always']} always solved, {a['never']} never, {a['repeated'] - a['always'] - a['never']} now and then")
        print(f"  usual run    {a['steps']} steps, {a['seconds']:.1f} s, {a['tokens']:,} tokens; the slowest 5% take {a['slow']:.1f} s or more")
        if a["cost"] is not None:
            each = f", {reports.amount(a['cost_per_pass'], a['currency'])} per solved task" if a["cost_per_pass"] is not None else ""
            print(f"  cost         {reports.amount(a['cost'], a['currency'])} per run{each}")
    if view["tools"]:
        print("tools")
        for t in view["tools"]:
            print(f"  {t['name']:24}{t['calls']:6} calls  {t['errors']:5} errors  {t['broke']:5} in a step that broke a run")
    return 0


def cmd_check(args) -> int:
    harness, tasks, model = load_harness(args), load_tasks(args), make_model(args)
    progress = Progress("Task", len(tasks))
    result = check_setup(harness, tasks, model, each=progress.step)
    progress.clear()
    for text in result.problems:
        print(f"PROBLEM  {text}")
    for text in result.notes:
        print(f"note     {text}")
    if result.ready:
        print(f"Ready. {sum(r.passed for r in result.runs)} of {len(result.runs)} runs passed, and all of them can be repeated exactly.")
        tokens = f" and {result.tokens_per_failure:,} written tokens" if result.tokens_per_failure else ""
        cost = ""
        if args.price:
            read, write, currency = setup.price(args.price)
            cost = f", about {reports.amount((result.tokens_in_per_failure * read + result.tokens_per_failure * write) / 1e6, currency)}"
        print(f"Finding the cause of one failure will take roughly {result.calls_per_failure} model calls{tokens}{cost}.")
        next_step("faultline record       runs the agent on more tasks and saves the runs")
    machine(args, {"ready": result.ready, "problems": result.problems, "notes": result.notes, "ignore": result.ignore, "runs": len(result.runs),
                   "passed": sum(r.passed for r in result.runs), "calls_per_failure": result.calls_per_failure,
                   "tokens_in_per_failure": result.tokens_in_per_failure, "tokens_out_per_failure": result.tokens_per_failure})
    return 0 if result.ready else 1


def kind_of(field: str | None):
    """Tasks grouped by one of their fields."""
    return (lambda task: str(task.get(field)) if isinstance(task, dict) and field in task else None) if field else None


def cmd_dataset(args) -> int:
    store = Store(args.db)
    if not args.name:
        for d in store.datasets():
            tasks = store.dataset(d["name"])["tasks"]
            test = sum(datasets.part(t) == datasets.TEST for t in tasks)
            print(f"{d['name']:24} version {d['version']}, {len(tasks)} tasks, {test} of them set aside for tests and used {d['uses']} times")
        if not store.datasets():
            print("no datasets yet; `faultline dataset NAME --tasks FILE` or `faultline dataset NAME --from-runs` makes one")
        return 0
    if not (args.tasks or args.from_runs):
        versions = store.dataset_versions(args.name)
        if not versions:
            raise SystemExit(f"there is no dataset {args.name}; add tasks with --tasks FILE or --from-runs")
        for v in versions:
            print(f"version {v['version']}: {len(v['tasks'])} tasks")
        return 0
    tasks = load_tasks(args) if args.tasks else []
    if args.from_runs:
        # The outcome a person or the check gave stays with the run; what is collected here is the task.
        tasks += [r["task"] for r in store.list(status=args.status, limit=args.count)]
    out = datasets.add(store, args.name, tasks, args.replace)
    print(f"{args.name} is at version {out['version']} with {out['tasks']} tasks ({out['added']} added, {out['removed']} removed)")
    print(f"{out['test']} of them are set aside: `--tasks dataset:{args.name}:test` works for compare and rulebook try only, and nothing learns from them")
    return 0


def cmd_rulebook(args) -> int:
    store = Store(args.db)
    if args.action in ("show", "try", "approve", "renew") and args.number is None:
        raise SystemExit(f"which version? `faultline rulebook {args.action} NUMBER`")
    if args.action == "list":
        for b in store.rulebooks():
            kept = rulebook.rules_of(b)
            print(f"version {b['number']}: {b['state']}, {len(kept)} rules for {b['agent'] or 'agent'}" + "".join(
                f"\n    {t['model'] or 'model'}: {t['before']['passed']} of {t['before']['total']} without them, {t['after']['passed']} with them on unseen tasks"
                f"{'' if rulebook.helped(t) else ', not shown to help'}" for t in b["trials"]))
        if not store.rulebooks():
            print("no rules yet; `faultline rules` learns them")
    elif args.action == "show":
        b = rulebook.get(store, args.number)
        for p in b["proofs"]:
            print(f"{'keep  ' if p['accepted'] else 'reject'} {p['rule']['text']}  {p['reason']}")
        for t in b["trials"]:
            for bad in t["worse"]:
                print(f"spoiled a task on {t['model']}: run {bad['id']}  {bad['reason']}")
        for when, what in b["history"]:
            print(f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(when))}  {what}")
    elif args.action == "try":
        book, model = rulebook.get(store, args.number), make_model(args)
        if not args.tasks:
            raise SystemExit("say on which tasks with --tasks. They must be ones the rules were not learned from")
        tasks = load_tasks(args, for_test=True)
        unseen = rulebook.fresh(book, tasks)
        if len(unseen) < len(tasks):
            print(f"{len(tasks) - len(unseen)} tasks are left out, because the rules were learned from them")
        if not unseen:
            raise SystemExit("no unseen tasks are left; take others, for example with --start")
        harness, progress = load_harness(args), Progress("Run", 2 * len(unseen))

        def each(run):
            store.add(run)
            progress.step()

        guarded = rules_mod.Guarded(model, rulebook.rules_of(book), explain=book["explain"])
        result = compare((harness, model), (harness, guarded), unseen, args.workers, args.seed, each)
        progress.clear()
        summary = result.to_dict(f"rules version {args.number}", store.prices())
        store.save_comparison(summary)
        rulebook.tried(store, args.number, getattr(model, "name", ""), summary, args.tasks)
        print(f"{summary['before']['passed']} of {len(unseen)} passed without the rules, {summary['after']['passed']} with them. "
              f"{len(result.better)} newly pass, {len(result.worse)} newly fail, p = {result.p_value:.2g}")
        print(result.verdict)
        if result.p_value <= 0.05 and len(result.better) > len(result.worse):
            next_step(f"faultline rulebook approve {args.number}")
    elif args.action == "approve":
        book = rulebook.approve(store, args.number, args.days, args.anyway or "")
        print(f"version {args.number} is in use until {time.strftime('%Y-%m-%d', time.localtime(book['until']))}. Switch it on with --rules approved; "
              "`faultline rulebook undo` takes it back")
    elif args.action == "renew":
        book = rulebook.renew(store, args.number, args.days)
        print(f"version {args.number} is approved until {time.strftime('%Y-%m-%d', time.localtime(book['until']))}")
    else:
        book, before = rulebook.undo(store)
        print(f"version {book['number']} is taken back. " + (f"Version {before['number']} is in use again." if before else "No rules are in use now."))
    return 0


def cmd_compare(args) -> int:
    if not (args.to_harness or args.to_program or args.to_prompt or args.to_model or args.to_url or args.to_rules or args.to_param or args.to_temperature is not None):
        raise SystemExit("say what is new with --to-harness, --to-program, --to-prompt, --to-model, --to-url, --to-rules, --to-param or --to-temperature")
    new = argparse.Namespace(**{**vars(args), "model": args.to_model or args.model, "url": args.to_url or args.url,
                                "param": (args.param or []) + (args.to_param or []),
                                "temperature": args.temperature if args.to_temperature is None else args.to_temperature})
    store = Store(args.db)
    before = load_harness(args), with_rules(make_model(args), args.rules, store)
    fresh = make_model(new)
    if args.to_prompt:
        fresh = Reworded(fresh, Path(args.to_prompt).read_text(encoding="utf-8"))
    after = load_object(args.to_harness) if args.to_harness else load_harness(args, args.to_program), with_rules(fresh, args.to_rules or args.rules, store)
    tasks = load_tasks(args, for_test=True)
    progress = Progress("Run", 2 * len(tasks))
    save_price(args, store, before[1])
    if args.to_price or not args.to_model:  # another model has another price
        save_price(args, store, after[1], args.to_price)

    def each(run):
        store.add(run)
        progress.step()

    result = compare(before, after, tasks, args.workers, args.seed, each)
    progress.clear()
    changes = [f"{name} {value}" for name, value in (
        ("agent", args.to_harness or args.to_program), ("prompt", args.to_prompt), ("model", args.to_model), ("address", args.to_url), ("rules from", args.to_rules),
        ("temperature", args.to_temperature), ("setting", ", ".join(args.to_param or []))) if value not in (None, "")]
    summary = result.to_dict(" and ".join(changes), store.prices(), kind_of(args.by))
    store.save_comparison(summary)
    summarise(args.summary, reports.comparison_markdown(summary))
    for name, runs in (("before", result.before), ("after", result.after)):
        low, high = result.interval(runs)
        print(f"{name:7}{sum(r.passed for r in runs)} of {len(runs)} passed (likely between {low:.0%} and {high:.0%})")
        side = summary[name]
        cost = f", {reports.amount(side['cost'], side['currency'])}" if "cost" in side else ""
        print(f"       each run took {side['seconds']:.1f} s, {side['tokens']:,.0f} tokens{cost}")
    print(f"{len(result.better)} tasks newly pass, {len(result.worse)} newly fail, p = {result.p_value:.2g}")
    gain, least, most = result.difference
    print(f"the pass rate changed by {100 * gain:+.0f} points (likely between {100 * least:+.0f} and {100 * most:+.0f})")
    for name, was, now, n in reports.by_scenario(summary):
        print(f"  {name:32.32} {was} of {n} before, {now} of {n} after")
    for i in result.worse:
        print(f"  newly fails: task {i + 1}, run {result.after[i].id}  {result.after[i].reason}")
    print(result.verdict)
    machine(args, summary)
    if result.worse or result.better:
        next_step("faultline ui           shows this under Comparisons, with a link to every task that newly fails")
    if args.need is not None and sum(r.passed for r in result.after) < args.need * len(tasks):
        print(f"FAIL: fewer than {args.need:.0%} of the tasks pass")
        return 1
    return 1 if len(result.worse) > len(result.better) and result.p_value <= 0.05 else 0


def cmd_record(args) -> int:
    harness, store = load_harness(args), Store(args.db)
    model = with_rules(make_model(args), args.rules, store)
    save_price(args, store, model)
    tasks = load_tasks(args)
    different = len(tasks)
    tasks = tasks * max(1, args.repeat)
    progress = Progress("Run", len(tasks))

    def one(item):
        number, task = item
        run = record(harness, task, model, seed=args.seed + number)
        store.add(run)  # saved straight away, so an outage later loses nothing
        progress.step()
        return run

    with ThreadPoolExecutor(args.workers) as pool:
        runs = list(pool.map(one, enumerate(tasks)))
    progress.clear()
    print(f"{sum(r.passed for r in runs)} of {len(runs)} runs passed")
    for run in runs:
        if not run.passed:
            print(f"  {run.id}  {run.reason}")
    if args.repeat > 1:
        each = [[runs[i].passed for i in range(n, len(runs), different)] for n in range(different)]
        always, never = sum(all(e) for e in each), sum(not any(e) for e in each)
        print(f"Of {different} tasks tried {args.repeat} times, {always} were always solved, {never} never, {different - always - never} now and then.")
    if all(r.passed for r in runs):
        next_step("Nothing failed. Give it harder tasks, or more of them with --count.")
    else:
        next_step("faultline diagnose --save     finds and proves the step that broke each failed run")
    return 0


def cmd_diagnose(args) -> int:
    harness, model, store = load_harness(args), make_model(args), Store(args.db)
    settings = Settings(samples=args.samples, confirm=args.confirm, max_replays=args.max_replays, workers=args.workers,
                        max_calls=args.max_calls, max_cost=args.max_cost)
    save_price(args, store, model)
    price = store.prices().get(getattr(model, "name", ""))
    if args.max_cost is not None and price is None:
        raise SystemExit("--max-cost needs to know what the model costs: add --price READ,WRITE")
    aside = datasets.locked(store)
    ids = args.runs or [r["id"] for r in store.list(verdict="none", limit=args.count + len(aside)) if mark(r["task"]) not in aside][:args.count]
    if any((run := store.get(i)) and mark(run.task) in aside for i in args.runs):
        raise SystemExit("a task of one of these runs is set aside for tests in a dataset, so nothing may be learned from it")
    if not ids:
        print("no failed runs are waiting to be diagnosed")
    progress, proven, found = Progress("Looking into failure", len(ids)), 0, []
    for run_id in ids:
        progress.clear()
        progress.step()
        run = store.get(run_id)
        if run is None:
            raise SystemExit(f"no run {run_id}")
        if run.passed:
            print(f"{run_id}  passed, nothing to diagnose")
            continue
        result = diagnose(harness, run, model, settings, make_helper(args), price=price)
        store.save_diagnosis(result)
        progress.clear()
        proven += result.confirmed
        if result.confirmed and args.save:
            store.save_lesson(lessons_mod.make_lesson(run, result.proof))
        found.append(diagnosis_view(result, price))
        cost = f", {reports.amount(found[-1]['cost'], price[2])}" if price else ""
        print(f"{run_id}  {EXPLAIN[result.verdict]} ({result.replays} replays, {result.model_calls} model calls{cost})")
        for note in result.notes:
            print(f"    note: {note}")
        if result.detail:
            print("    " + textwrap.shorten(result.detail, 500, placeholder=" ..."))
        if result.proof:
            p = result.proof
            print(f"    fixed: {p.fixed_passes}/{p.fixed_runs} succeed, unchanged: {p.kept_passes}/{p.kept_runs}")
    if ids:
        print(f"{proven} of {len(ids)} causes proven" + ("" if args.save or not proven else ", not saved as tests (add --save to do that)"))
        next_step("faultline ui           shows where each run broke",
                  "faultline patterns     groups what keeps going wrong",
                  "faultline rules --out rules.json     learns rules that stop it")
    machine(args, found)
    return 0


def diagnosis_view(d, price=None) -> dict:
    """A diagnosis for other programs to read. Steps are counted from 1, as everywhere a person sees them."""
    return {"run": d.run_id, "verdict": d.verdict, "explanation": EXPLAIN[d.verdict], "detail": d.detail, "step": None if d.step is None else d.step + 1,
            "tested": [{"step": p.step + 1, "decision": describe(p.fix), "found_by": p.found_by, "confirmed": p.confirmed, "p_value": p.p_value,
                        "with_it": {"passed": p.fixed_passes, "runs": p.fixed_runs, "likely": wilson(p.fixed_passes, p.fixed_runs)},
                        "without_it": {"passed": p.kept_passes, "runs": p.kept_runs, "likely": wilson(p.kept_passes, p.kept_runs)}} for p in d.proofs],
            "restarts": [{**c, "step": c["step"] + 1} for c in d.curve], "replays": d.replays, "model_calls": d.model_calls, "tokens_in": d.tokens_in,
            "tokens_out": d.tokens, "cost": (d.tokens_in * price[0] + d.tokens * price[1]) / 1e6 if price else None, "currency": price[2] if price else None,
            "made_with": d.made, "notes": d.notes}


def cmd_guess(args) -> int:
    """For runs that cannot be replayed: a model reads the run and names a step."""
    model, store = make_model(args), Store(args.db)
    for run_id in args.runs:
        run = store.get(run_id)
        if run is None:
            raise SystemExit(f"no run {run_id}")
        step, why = judge.guess(run, model)
        where = "no step named" if step is None else f"step {step + 1}: {why}"
        print(f"{run_id}  {where}  (a guess from reading, not a proof)")
    return 0


def cmd_test(args) -> int:
    harness, model = load_harness(args), with_rules(make_model(args), args.rules, Store(args.db))
    files = sorted(Path(args.tests).glob("*.json"))
    if not files:
        raise SystemExit(f"no tests in {args.tests}")
    results = []
    for path in files:
        result = lessons_mod.run_lesson(json.loads(path.read_text(encoding="utf-8")), harness, model, args.samples, args.workers)
        good = result["passes"] / result["samples"] >= args.need
        results.append({"name": path.stem, "good": good, "detail": f"{result['passes']} of {result['samples']} attempts succeed, "
                        f"the old mistake came back {result['repeated_mistake']} times"})
        print(f"{'ok  ' if good else 'FAIL'} {path.stem}  {result['passes']}/{result['samples']} succeed, "
              f"old mistake repeated {result['repeated_mistake']} times")
    failed = sum(not r["good"] for r in results)
    if args.junit:
        Path(args.junit).write_text(reports.junit(results), encoding="utf-8")
    summarise(args.summary, reports.tests_markdown(results))
    print(f"{len(files) - failed} of {len(files)} tests passed")
    machine(args, results)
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

    store = Store(args.db)
    proofs = rules_mod.learn(load_harness(args), make_model(args), store, args.workers, args.limit, args.explain,
                            args.worth, show)
    if not proofs:
        print("the recorded runs do not suggest any rule yet")
    version = next((b["number"] for b in store.rulebooks()[:1]), None) if any(p.accepted for p in proofs) else None
    if version:
        print(f"saved as version {version} of the rules. They were proven on the runs they were learned from, so try them on others before you use them:")
        next_step(f"faultline rulebook try {version} --tasks TASKS --start 100000     tasks the rules have not seen")
    if args.out:
        kept = [{**p.rule.to_dict(), "explain": args.explain} for p in proofs if p.accepted]
        Path(args.out).write_text(json.dumps(kept, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"wrote {len(kept)} rules to {args.out}")
    return 0


def cmd_export(args) -> int:
    if args.traces:
        from .redact import Redactor
        store = Store(args.db)
        runs = [store.get(i) for i in args.runs or [r["id"] for r in store.list(limit=args.count)]]
        if None in runs:
            raise SystemExit(f"no run {args.runs[runs.index(None)]}")
        if not args.unredacted:
            hide = Redactor(args.hide or ())
            runs = [hide.run(r) for r in runs]
        text = json.dumps(importers.to_otel(runs), ensure_ascii=False)
        if args.out:
            Path(args.out).write_text(text, encoding="utf-8", errors="replace")
            print(f"wrote {len(runs)} runs to {args.out}" + ("" if args.unredacted else f", with {len(hide.known)} addresses, numbers and keys replaced. "
                                                            "Names of people are not recognised: look before you share"))
        else:
            sys.stdout.write(text)
        return 0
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


def cmd_bundle(args) -> int:
    store = Store(args.db)
    run, found = store.get(args.run_id), store.diagnosis(args.run_id)
    if run is None or found is None or found.proof is None:
        raise SystemExit(f"there is no proven cause for run {args.run_id}")
    out = args.out or f"failure-{args.run_id}.zip"
    try:
        private = bundle.write(out, run, found, load_harness(args), args.private)
    except bundle.Leaks as err:
        raise SystemExit(str(err)) from None
    print(f"wrote {out}" + (f", with what looks like {', '.join(f'{n} x {kind}' for kind, n in sorted(private.items()))} inside: share it only with who may see that" if private else ""))
    next_step(f"faultline verify {out}     repeats the proof on any machine, without a model")
    return 0


def cmd_verify(args) -> int:
    model = make_model(args) if args.model else None
    result = bundle.verify(args.file, load_harness(args) if args.harness else None, model, Settings(workers=args.workers, max_calls=args.max_calls))
    print(f"Step {result['step']} was:  {result['was']}\nInstead:     {result['instead']}\n")
    if result["problem"]:
        print(f"This could not be repeated here: {result['problem']}")
    else:
        print(f"{'ok  ' if result['fails_again'] else 'FAIL'} with the decisions as they were, the run fails again in the same way")
        if result["passes_with_fix"] is not None:
            print(f"{'ok  ' if result['passes_with_fix'] else 'FAIL'} with step {result['step']} replaced, it passes")
        if m := result["measured"]:
            print(f"{'ok  ' if m['confirmed'] else 'FAIL'} with your model, {m['with_it'][0]} of {m['with_it'][1]} replays succeed with the change and "
                  f"{m['without_it'][0]} of {m['without_it'][1]} without it")
    print("The claim holds." if result["holds"] else "The claim does not hold here.")
    machine(args, result)
    return 0 if result["holds"] else 1


def cmd_prune(args) -> int:
    count = Store(args.db).prune(args.days, args.also_failed, args.dry_run)
    print(f"{'would remove' if args.dry_run else 'removed'} {count} runs older than {args.days:g} days. Marked runs, proven causes and saved tests are kept"
          + ("." if args.also_failed else ", and so are failed runs."))
    return 0


def cmd_import(args) -> int:
    store, empty = Store(args.db), False
    for name in args.files:
        try:
            notes: list[str] = []
            runs = importers.load(Path(name).read_text(encoding="utf-8"), notes)
        except (ValueError, KeyError, TypeError, AttributeError) as err:
            raise SystemExit(f"{name} is not a conversation or trace file this can read: {err}") from None
        store.add(*runs)
        print(f"{name}: {len(runs)} runs")
        for note in notes:
            print(f"  note: {note}")
        empty |= not runs
    return 1 if empty else 0


def cmd_ui(args) -> int:
    from .server import serve
    harness = load_harness(args) if args.harness or args.program else None
    model = make_model(args) if args.model else None
    save_price(args, Store(args.db), model)
    if model is None or harness is None:
        print("Only looking: to replay runs from the page, set up an agent and a model with `faultline init`.")
    serve(Store(args.db), harness, model, make_helper(args), args.port, args.workers, args.open)
    return 0


def cmd_demo(args) -> int:
    from . import demo
    from .server import serve
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        store = Store(args.db or Path(folder) / "demo.db")
        print("This demo uses a small scripted stand-in instead of an AI model. It needs no key and costs nothing.\n")
        runs = [record(demo.harness, demo.make_task(n), demo.model, seed=n) for n in range(150)]
        store.add(*runs)
        failed = [r for r in runs if not r.passed]
        print(f"1. Recorded {len(runs)} runs of a returns desk. {len(failed)} failed.")
        for run in failed:
            found = diagnose(demo.harness, run, demo.model)
            store.save_diagnosis(found)
            if found.confirmed:
                store.save_lesson(lessons_mod.make_lesson(run, found.proof))
        print(f"2. Replayed them and proved which step broke {len(store.lessons())}. In the other {len(failed) - len(store.lessons())} no restart ever succeeds.")
        kept = [p.rule for p in rules_mod.learn(demo.harness, demo.model, store) if p.accepted]
        print(f"3. Learned from them: {' '.join(r.text for r in kept) or 'no rule was good enough to keep.'}")
        fresh = [demo.make_task(n) for n in range(1000, 1100)]
        result = compare((demo.harness, demo.model), (demo.harness, rules_mod.Guarded(demo.model, kept)), fresh, each=store.add)
        view = result.to_dict("the learned rules")
        store.save_comparison(view)
        if book := next(iter(store.rulebooks()), None):
            rulebook.tried(store, book["number"], demo.model.name, view, "100 new tasks")
        print(f"4. On 100 new tasks: {sum(r.passed for r in result.before)} passed before, {sum(r.passed for r in result.after)} with the rules.")
        print("   Their failures have not been looked into. That is left for you to try.")
        if args.page:
            next_step("look around in the browser. Press Ctrl+C here to stop. Then `faultline init` sets it up for your own agent.")
            serve(store, demo.harness, demo.model, port=args.port, open_page=args.open)
        store.close()
    return 0


def cmd_init(args) -> int:
    ask = sys.stdin.isatty() and not args.yes
    if (Path(setup.FILE)).exists():
        setup.write(".", {})  # explains what to do
    settings = {k: getattr(args, k) for k in ("harness", "program", "folder", "check", "irreversible", "ignore", "keep", "skip", "readable", "service", "pass_env", "tasks", "url", "model", "key_env")}
    settings["isolation"] = args.isolation if args.isolation == "off" else None
    settings["env"] = dict(item.partition("=")[::2] for item in args.env or []) or None
    settings["timeout"] = args.timeout if args.timeout != 600 else None
    if ask:
        print("Press Enter to take what is in [brackets].")
        if not settings["harness"] and not settings["program"]:
            answer = input('Command that starts your agent, such as "python my_agent.py {task}" [none, write me an example in Python]: ').strip()
            if answer and not answer.startswith("none"):
                settings["program"] = answer
        if settings["program"] and not settings["tasks"]:
            settings["tasks"] = input("File with one task per line, as JSON [tasks.jsonl]: ").strip() or "tasks.jsonl"
        if settings["program"] and not settings["folder"]:
            settings["folder"] = input("Folder it works in, copied for every run [.]: ").strip() or "."
        if settings["program"] and not settings["check"]:
            settings["check"] = input('Command that succeeds if the agent did well, such as "pytest -q" [none, the task\'s "answer" must be printed]: ').strip()
            settings["check"] = None if settings["check"].startswith("none") else settings["check"] or None
        for key, question, usual in (
                ("url", "Address of an OpenAI-compatible model service", "http://127.0.0.1:8080/v1"),
                ("model", "Name of the model", "my-model"),
                ("key_env", "Name of the environment variable that holds the key, not the key itself", "none")):
            if not settings[key]:
                answer = input(f"{question} [{usual}]: ").strip() or usual
                settings[key] = None if answer == "none" else answer
    if settings["program"] and not settings["tasks"]:
        raise SystemExit("say what the program should be tried on with --tasks: a file with one task per line, as JSON")
    own = ":" in (settings["model"] or "") and not settings["url"]  # a model written in Python has no address
    settings["url"] = settings["url"] or (None if own else "http://127.0.0.1:8080/v1")
    settings["model"] = settings["model"] or "my-model"
    if settings["key_env"]:
        setup.key_name(settings["key_env"])
    for name in setup.write(".", settings):
        print(f"wrote {name}")
    if settings["program"] and not settings["check"]:
        print('Every task needs an "answer" that a good run prints. Or give a command that decides, with --check.')
    lines = ["faultline check        tries the agent and says what to change"]
    if not args.harness and not settings["program"]:
        lines.insert(0, "my_agent.py            works as it is; put your own agent in place of the example")
    next_step(*lines)
    return 0


def cmd_report(args) -> int:
    from .server import static_page
    Path(args.out).write_text(static_page(Store(args.db), args.count), encoding="utf-8", errors="replace")
    print(f"wrote {args.out}")
    return 0


class Parser(argparse.ArgumentParser):
    def error(self, message: str):
        """Say what was probably meant, and where a missing setting can be kept."""
        for action in self._actions:
            if isinstance(action, argparse._SubParsersAction) and "invalid choice" in message:
                word = message.split("'")[1]
                near = difflib.get_close_matches(word, action.choices, 1)
                message = f"there is no command {word!r}." + (f" Did you mean `faultline {near[0]}`?" if near else " Run `faultline` to see them.")
        if "required" in message and "--" in message:
            message += f"\n`faultline init` saves these in {setup.FILE}, so you type them once."
        self.exit(2, f"{self.prog}: {message}\n")


def parser(saved: dict | None = None) -> argparse.ArgumentParser:
    """``saved`` settings stand in for flags that are not given."""
    saved = saved or {}
    top = Parser(prog="faultline", description="Find the decision that broke an AI agent run, and prove it.",
                 epilog=f"Settings can be kept in {setup.FILE} (see `faultline init`). A flag wins over the file.")
    commands = top.add_subparsers(dest="command", metavar="COMMAND")

    def add(name, run, help_text, model=False):
        p = commands.add_parser(name, help=help_text)
        p.set_defaults(run=run)
        p.add_argument("--db", default="faultline.db", help="where runs are stored")
        if model:
            if name not in ("guess", "judge"):
                add_agent(p)
            p.add_argument("--model", required=name not in ("ui", "mcp", "rulebook", "verify"), help="model name, or module:object for your own")
            p.add_argument("--url", help="OpenAI-compatible address, for example http://127.0.0.1:8080/v1")
            p.add_argument("--key-env", help="environment variable that holds the API key")
            p.add_argument("--temperature", type=float, default=0.7)
            p.add_argument("--price", metavar="READ,WRITE", help="what a million tokens cost to read and to write, such as 0.15,0.60")
            p.add_argument("--max-tokens", type=int, default=512, help="longest reply")
            p.add_argument("--param", action="append", metavar="NAME=VALUE",
                           help="extra field for the model service, such as reasoning_effort=low; may be repeated")
            p.add_argument("--workers", type=int, default=8)
        return p

    def add_agent(p):
        p.add_argument("--harness", help="module:object describing your agent")
        g = p.add_argument_group("an agent as it is", "any program that asks its model at OPENAI_BASE_URL or ANTHROPIC_BASE_URL")
        g.add_argument("--program", metavar="COMMAND", help='how to start it, such as "python my_agent.py {task}"')
        g.add_argument("--folder", help="what it works in; every run gets a fresh copy")
        g.add_argument("--check", metavar="COMMAND", help='succeeds if the agent did, such as "pytest -q"; without it, the "answer" of a task must be printed')
        g.add_argument("--irreversible", action="append", metavar="TOOL", help="a tool a replay must never let it use again; may be repeated")
        g.add_argument("--ignore", action="append", metavar="PATTERN", help="text that may differ in a replay, such as 'in [0-9.]+s'")
        g.add_argument("--keep", action="append", metavar="FILE", help="put back as it was before the check, such as the tests")
        g.add_argument("--skip", action="append", metavar="PATTERN", help="files of the folder that are not copied, such as node_modules")
        g.add_argument("--env", action="append", metavar="NAME=VALUE", help="environment variable for it; {url} is the model's address")
        g.add_argument("--pass-env", action="append", metavar="NAME", help="variable of your environment it may see; the others are kept back")
        g.add_argument("--isolation", choices=("on", "off"), default="on", help="on: it can only change its copy of the folder, and has no network. "
                       "off: every replay can do again whatever it does to real systems")
        g.add_argument("--readable", action="append", metavar="PATH", help="file or folder elsewhere that it may read")
        g.add_argument("--service", action="append", metavar="COMMAND=PORT", help="stand-in to start beside it, such as a pretend API and the port it answers on")
        g.add_argument("--timeout", type=float, default=600, help="most seconds one run may take (default %(default)g)")
        g.add_argument("--name", help="what to call the agent")

    def add_helper(p):
        p.add_argument("--helper", help="stronger model asked for a better decision when the agent finds none")
        p.add_argument("--helper-url")

    def add_tasks(p, count):
        p.add_argument("--tasks", required=True, help="JSON Lines file, or module:function called with a number")
        p.add_argument("--count", type=int, default=count)
        p.add_argument("--start", type=int, default=0)

    def add_page(p):
        p.add_argument("--port", type=int, default=8321)
        p.add_argument("--no-open", dest="open", action="store_false", help="do not open the browser")

    p = commands.add_parser("demo", help="try everything on a made-up agent: no model, key or setup needed")
    p.set_defaults(run=cmd_demo)
    p.add_argument("--db", help="keep the demo's runs in this file")
    p.add_argument("--no-page", dest="page", action="store_false", help="only print what happens")
    add_page(p)

    p = commands.add_parser("init", help=f"write {setup.FILE} and a starter agent, so that flags are not needed again")
    p.set_defaults(run=cmd_init)
    add_agent(p)
    p.add_argument("--tasks", help="JSON Lines file, or module:function called with a number")
    p.add_argument("--url", help="OpenAI-compatible address")
    p.add_argument("--model")
    p.add_argument("--key-env", help="name of the environment variable that holds the API key, not the key itself")
    p.add_argument("--yes", action="store_true", help="ask nothing")

    p = add("check", cmd_check, "see whether your agent can be replayed, and what a diagnosis will cost", model=True)
    add_tasks(p, 5)

    p = add("compare", cmd_compare, "run two versions of an agent on the same tasks and tell whether the change helped", model=True)
    add_tasks(p, 50)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--rules", help="rules used by both versions, unless --to-rules is given")
    p.add_argument("--to-harness", help="the new agent")
    p.add_argument("--to-program", metavar="COMMAND", help="the new agent, as a command")
    p.add_argument("--to-prompt", metavar="FILE", help="a text file that replaces the agent's system prompt")
    p.add_argument("--to-price", metavar="READ,WRITE")
    p.add_argument("--by", metavar="FIELD", help="also count for each value of this field of the tasks")
    p.add_argument("--need", type=float, help="fail if a smaller share of tasks than this passes afterwards, such as 0.8")
    p.add_argument("--summary", metavar="FILE", help="add the result to this file as Markdown, for example $GITHUB_STEP_SUMMARY")
    p.add_argument("--to-model")
    p.add_argument("--to-url")
    p.add_argument("--to-rules")
    p.add_argument("--to-temperature", type=float)
    p.add_argument("--to-param", action="append", metavar="NAME=VALUE")

    p = add("record", cmd_record, "run the agent on tasks and save every run", model=True)
    add_tasks(p, 20)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--repeat", type=int, default=1, help="run every task this many times, to see how reliably it is solved")
    p.add_argument("--rules", help="run with these rules switched on (a file from `faultline rules --out`, or the word approved)")

    p = add("diagnose", cmd_diagnose, "find and prove the breaking step of failed runs", model=True)
    p.add_argument("runs", nargs="*", help="run ids; without any, every failed run not diagnosed yet")
    p.add_argument("--count", type=int, default=100)
    p.add_argument("--samples", type=int, default=Settings.samples)
    p.add_argument("--confirm", type=int, default=Settings.confirm)
    p.add_argument("--max-replays", type=int, default=Settings.max_replays)
    p.add_argument("--max-calls", type=int, help="most model calls to spend on one failure")
    p.add_argument("--max-cost", type=float, help="most money to spend on one failure, in the currency of --price")
    p.add_argument("--save", action="store_true", help="save proven failures as tests and training examples")
    add_helper(p)

    p = add("judge", cmd_judge, "let a model decide whether runs went well, after measuring how often it is right", model=True)
    p.add_argument("runs", nargs="*", help="run ids; without any, every run nobody has judged yet")
    p.add_argument("--rubric", required=True, help="the rule a good run must meet, or a text file with it")
    p.add_argument("--votes", type=int, default=3)
    p.add_argument("--count", type=int, default=100)
    p.add_argument("--measure", type=int, default=50, help="runs with a known outcome to measure the judge on")
    p.add_argument("--need", type=float, default=0.6, help="agreement beyond luck it must reach (default %(default)s)")
    p.add_argument("--anyway", action="store_true", help="judge even if the agreement is too low")

    add("overview", cmd_overview, "pass rates, cost, time, tool errors and reliability of every agent")

    p = commands.add_parser("listen", help="record an agent you already have, by changing only the address it calls its model at")
    p.set_defaults(run=cmd_listen)
    p.add_argument("--db", default="faultline.db", help="where runs are stored")
    p.add_argument("--url", required=True, help="the real address of the model service")
    p.add_argument("--port", type=int, default=8322)
    p.add_argument("--name", default="listened", help="what to call the agent")
    p.add_argument("--rules", help="switch these rules on for the agent (a file from `faultline rules --out`, or the word approved)")
    p.add_argument("--for-model", metavar="NAME", help="with --rules approved: the model the agent uses, to check that they were tried with it")
    p.add_argument("--sample", type=float, default=1, metavar="SHARE", help="keep only this share of the runs, chosen by chance, such as 0.1")
    p.add_argument("--redact", action="store_true", help="replace email addresses, phone and card numbers and keys before anything is saved")
    p.add_argument("--hide", action="append", metavar="PATTERN", help="also replace text like this, such as 'CUST-\\d+'; may be repeated")
    p.add_argument("--keep-days", type=float, help="at the start, remove runs older than this; failed, marked and saved ones stay")

    p = add("prune", cmd_prune, "remove old runs nobody needs any more")
    p.add_argument("--days", type=float, required=True, help="remove runs older than this")
    p.add_argument("--also-failed", action="store_true", help="failed runs too; marked runs, proven causes and saved tests always stay")
    p.add_argument("--dry-run", action="store_true", help="only say how many")

    p = add("mcp", cmd_mcp, "let a coding assistant look at the runs and prove causes (an MCP server)", model=True)
    add_helper(p)
    p.add_argument("--allow-replays", action="store_true", help="also let it run the agent again; without this it can only look")
    p.add_argument("--max-calls", type=int, default=2000, help="most model calls it may cause until it is closed (default %(default)s)")

    p = add("guess", cmd_guess, "let a model name the step of a run that cannot be replayed", model=True)
    p.add_argument("runs", nargs="+")

    p = add("test", cmd_test, "check that old failures stay fixed", model=True)
    p.add_argument("tests", metavar="TESTS", help="folder with the test files from `faultline export --tests`")
    p.add_argument("--samples", type=int, default=10)
    p.add_argument("--need", type=float, default=0.8, help="share of attempts that must succeed")
    p.add_argument("--rules", help="test with these rules switched on")
    p.add_argument("--junit", metavar="FILE", help="write the result as JUnit XML, which most build systems show")
    p.add_argument("--summary", metavar="FILE", help="add the result to this file as Markdown, for example $GITHUB_STEP_SUMMARY")

    add("patterns", cmd_patterns, "group the proven failures by what went wrong")

    p = add("rules", cmd_rules, "learn safety rules from proven failures and prove them by replay", model=True)
    p.add_argument("--limit", type=int, default=60, help="most failed and most passed runs to replay for each rule")
    p.add_argument("--explain", action="store_true",
                   help="tell the model which rule it broke when it is asked again; best for models that were not fine-tuned")
    p.add_argument("--worth", type=float, default=rules_mod.WORTH,
                   help="failed runs a rule must save for every good run it spoils (default %(default)s)")
    p.add_argument("--out", help="write the rules that were kept to this file")

    p = add("bundle", cmd_bundle, "put a proven cause into one file that anybody can check")
    p.add_argument("run_id")
    add_agent(p)
    p.add_argument("--url", help=argparse.SUPPRESS)
    p.add_argument("--key-env", help=argparse.SUPPRESS)
    p.add_argument("--out", help="name of the file")
    p.add_argument("--private", action="store_true", help="allow email addresses, numbers and keys in it")

    p = add("verify", cmd_verify, "check the claim in a bundle: repeats the run without a model, or fully with yours", model=True)
    p.add_argument("file")
    p.add_argument("--max-calls", type=int, default=1000, help="most model calls to spend (default %(default)s)")

    p = add("rulebook", cmd_rulebook, "versions of the learned rules: try them on unseen tasks, approve one, take it back", model=True)
    p.add_argument("action", nargs="?", choices=("list", "show", "try", "approve", "renew", "undo"), default="list")
    p.add_argument("number", nargs="?", type=int, help="which version")
    p.add_argument("--tasks", help="for try: tasks the rules were not learned from")
    p.add_argument("--count", type=int, default=100)
    p.add_argument("--start", type=int, default=0)
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--days", type=float, default=rulebook.GOOD_FOR, help="how long an approval lasts (default %(default)s)")
    p.add_argument("--anyway", metavar="REASON", help="approve without proof on unseen tasks; the reason is kept")

    p = add("dataset", cmd_dataset, "named collections of tasks with versions and a part set aside for tests")
    p.add_argument("name", nargs="?", help="without it, all are listed")
    p.add_argument("--tasks", help="add these: a JSON Lines file, or module:function called with a number")
    p.add_argument("--from-runs", action="store_true", help="add the tasks of recorded runs")
    p.add_argument("--status", choices=("failed", "passed"), help="with --from-runs: only of runs like this")
    p.add_argument("--replace", action="store_true", help="the new version holds only these")
    p.add_argument("--count", type=int, default=1000)
    p.add_argument("--start", type=int, default=0)

    p = add("export", cmd_export, "write training examples or test files")
    p.add_argument("--format", choices=lessons_mod.FORMATS, default="repaired")
    p.add_argument("--out")
    p.add_argument("--tests", metavar="FOLDER", help="write regression tests here instead")
    p.add_argument("--traces", action="store_true", help="write runs as OpenTelemetry JSON instead, which other trace tools can read")
    p.add_argument("--runs", nargs="*", help="with --traces: which runs; without any, the newest")
    p.add_argument("--count", type=int, default=100)
    p.add_argument("--hide", action="append", metavar="PATTERN", help="with --traces: also replace text like this")
    p.add_argument("--unredacted", action="store_true", help="with --traces: leave email addresses, numbers and keys in")

    p = add("import", cmd_import, "read runs saved by other tools")
    p.add_argument("files", nargs="+")

    p = add("ui", cmd_ui, "open the local web page", model=True)
    add_page(p)
    add_helper(p)

    p = add("report", cmd_report, "save the page with its data as one HTML file")
    p.add_argument("out")
    p.add_argument("--count", type=int, default=200)

    for name in ("check", "compare", "diagnose", "test", "verify"):
        commands.choices[name].add_argument("--json", action="store_true", help="write the result as JSON; the text for people goes to the error stream")

    for name, p in commands.choices.items():
        if name in ("demo", "init", "verify"):  # a bundle is checked with what is in it, and never with a model by surprise
            continue
        for action in p._actions:
            # How many tasks to run is asked of the commands that run tasks, not of a report or a diagnosis.
            if action.dest in saved and (action.dest != "count" or name in ("record", "compare")) and not (action.dest == "tasks" and name == "dataset"):
                action.default, action.required = saved[action.dest], False
    return top


def _interrupted(*_):
    stop_all()  # programs do not hear Ctrl+C themselves
    raise KeyboardInterrupt


def main(argv=None) -> int:
    saved = setup.load()
    args = parser(saved).parse_args(argv)
    if saved.get("program") and getattr(args, "harness", None):
        args.program = None  # a flag wins over the file, also when it is about the other way to name an agent
    for stream in (sys.stdout, sys.stderr):  # an old Windows console cannot print every character
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    if args.command is None:
        print(GUIDE)
        return 0
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT, _interrupted)
        signal.signal(signal.SIGTERM, _interrupted)
    try:
        if getattr(args, "json", False):
            args.json_to = sys.stdout
            with contextlib.redirect_stdout(sys.stderr):
                return args.run(args)
        return args.run(args)
    except KeyboardInterrupt:
        print("\nStopped. Everything finished so far is saved.", file=sys.stderr)
        return 130
    except BrokenPipeError:  # the reader, such as `head`, has seen enough
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except ModelError as err:
        print(f"The model could not be reached: {err}\nIs the model service running, and is its address right (--url, or \"url\" in {setup.FILE})?", file=sys.stderr)
        return 2
    except (CheckError, FileNotFoundError, zipfile.BadZipFile, sqlite3.DatabaseError, rulebook.NotFit, datasets.LockedTask) as err:
        print(f"Stopped: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
