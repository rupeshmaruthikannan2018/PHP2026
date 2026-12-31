"""Compare three ways to trim the same policies, on workloads whose needs are known because this program made them.

    python tools/compare.py --old FOLDER_WITH_0.11.0 [--seed N] [--each 25] [--mixed]

  logs only   removes every action the logs do not show, which is what a plain "not used in 90 days" list suggests
  0.11.0      the version before this one, from a git worktree
  this one    the code beside this file

Each kind of workload is counted by itself, because how common each kind is in real accounts is not known. The logs leave out what
CloudTrail leaves out, by the same table of record types that both versions use, so a mistake in that table would not show here.

The kinds were picked after the weak points of 0.11.0 were known, so they flatter the new version. --mixed is the fairer test: every
role gets a random start, a random number of working days, and any mix of timetables, wiring, sharing and rare needs.
"""
from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
from trimguard import catalog  # noqa: E402
from trimguard.iam import allows  # noqa: E402
from trimguard.restore import _held  # noqa: E402
from trimguard.tfmodel import Project  # noqa: E402

ACCOUNT, START, DAYS = "111122223333", datetime(2026, 8, 1, tzinfo=timezone.utc), 120
SERVICES = ("ec2", "rds", "ecs", "ecr", "glue", "athena", "cloudformation", "route53", "elasticache", "redshift", "backup", "ssm",
            "secretsmanager", "states", "autoscaling", "elasticfilesystem", "cloudwatch", "logs")
SILENT = {"sqs": ("SendMessage", "ReceiveMessage", "DeleteMessage"), "sns": ("Publish",), "dynamodb": ("GetItem", "PutItem", "Query"),
          "s3": ("GetObject", "PutObject")}
KINDS = {
    "steady work": "works several times a week",
    "a monthly job": "has a job on the first of each month as well",
    "work the logs leave out": "also sends messages or reads objects, which this trail does not record",
    "yearly job, timetable in the code": "has a job in January, started by a rule in the same code",
    "new role": "started ten days before the logs end, and has a monthly job too",
    "hardly used": "worked on two days, and needs one more thing now and then",
    "policy shared with other code": "its policy is an output, and a role elsewhere needs other parts of it",
    "yearly job nobody wrote down": "has a job in January that neither the logs nor the code mention"}


def pool() -> dict:
    """Permissions whose use CloudTrail records as a management event of the same name."""
    out = defaultdict(list)
    for a in catalog.all_actions():
        if a.split(":")[0] in SERVICES and catalog.visibility(a)[0] == catalog.MANAGEMENT and _maps(a):
            out[a.split(":")[0]].append(a)
    return {s: a for s, a in out.items() if len(a) >= 12}


def record(who: str, action: str, day: float) -> dict:
    service, name = action.split(":")
    source = "monitoring" if service == "cloudwatch" else service
    return {"userIdentity": {"type": "AssumedRole", "sessionContext": {"sessionIssuer": {"arn": f"arn:aws:iam::{ACCOUNT}:role/{who}"}}},
            "eventSource": f"{source}.amazonaws.com", "eventName": name, "awsRegion": "us-east-1", "recipientAccountId": ACCOUNT,
            "eventTime": (START + timedelta(days=day)).strftime("%Y-%m-%dT%H:%M:%SZ"), "requestParameters": {},
            "readOnly": name.startswith(("Get", "List", "Describe"))}


def _maps(action: str) -> bool:
    """Whether the log entry of a call leads back to the permission of the same name."""
    from trimguard.events import Usage, _consume
    u = Usage()
    _consume(u, record("x", action, 0))
    return any(a == action for _, a, _ in u.seen)


def workload(kind: str, name: str, rng, known: dict) -> dict:
    """{needs, granted, log, code}"""
    home, other = rng.sample(sorted(known), 2)
    actions = rng.sample(known[home], 9) + rng.sample(known[other], 5)
    rng.shuffle(actions)
    usual, rare = actions[:3], actions[3:5]
    days = [d + rng.random() for d in range(0, DAYS, 3)]
    needs, log, code, outside = set(usual), [], "", set()
    if kind == "new role":
        days = [DAYS - 10 + n + rng.random() for n in range(9)]
        needs |= set(rare)
    if kind == "hardly used":
        days = [40 + rng.random(), 77 + rng.random()]
        needs |= set(rare)
    log += [record(name, a, d) for d in days for a in usual]
    if kind == "a monthly job":
        needs |= set(rare)
        log += [record(name, a, d + .2) for d in (0, 31, 61, 92) for a in rare]
    if kind.startswith("yearly"):
        needs |= set(rare)
    if kind == "yearly job, timetable in the code":
        code = f'''
resource "aws_cloudwatch_event_rule" "{name}" {{
  name                = "{name}"
  schedule_expression = "cron(0 3 {rng.randint(2, 28)} 1 ? *)"
}}
resource "aws_cloudwatch_event_target" "{name}" {{
  rule     = aws_cloudwatch_event_rule.{name}.name
  arn      = "arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:close"
  role_arn = aws_iam_role.{name}.arn
}}
'''
    if kind == "work the logs leave out":
        s = rng.choice(sorted(SILENT))
        silent = {f"{s}:{a}" for a in SILENT[s]}
        needs |= silent
        actions = [*actions, *silent]
    if kind == "policy shared with other code":
        outside = set(rare)
        log += [record(f"{name}-elsewhere", a, d + .3) for d in days for a in rare]
        code = f'output "{name}" {{\n  value = aws_iam_policy.{name}.arn\n}}\n'
    return {"kind": kind, "name": name, "needs": needs | outside, "granted": set(actions), "log": log,
            "told": needs | outside, "code": _code(name, actions, bool(outside)) + code}


def _code(name: str, actions, own: bool) -> str:
    """The role with its policy, inline or as a policy of its own."""
    body = json.dumps({"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": sorted(actions), "Resource": "*"}]}, indent=2)
    trust = json.dumps({"Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "ec2.amazonaws.com"}}]})
    policy = f'''resource "aws_iam_policy" "{name}" {{
  name   = "{name}"
  policy = jsonencode({body})
}}
resource "aws_iam_role_policy_attachment" "{name}" {{
  role       = aws_iam_role.{name}.name
  policy_arn = aws_iam_policy.{name}.arn
}}
''' if own else f'''resource "aws_iam_role_policy" "{name}" {{
  name   = "{name}"
  role   = aws_iam_role.{name}.name
  policy = jsonencode({body})
}}
'''
    return f'''resource "aws_iam_role" "{name}" {{
  name               = "{name}"
  assume_role_policy = jsonencode({trust})
}}
''' + policy


def mixed(name: str, rng, known: dict, until: int = DAYS) -> dict:
    """A role put together by chance. `told` are the needs that the code or the kind of log could warn about.
    It goes on working at the same pace until the day `until`; `rng` decides the same things whatever that day is."""
    home, other = rng.sample(sorted(known), 2)
    actions = rng.sample(known[home], 9) + rng.sample(known[other], 5)
    rng.shuffle(actions)
    usual, job, rare, theirs = actions[:3], actions[3:5], actions[5:6], actions[6:8]
    first, count = rng.uniform(0, 115), rng.choice([1, 2, 3, 5, 10, 30, 60])
    needs, told, silent, code = set(usual), set(), set(), ""
    log = [record(name, a, rng.uniform(first, DAYS)) for _ in range(count) for a in usual]
    more = random.Random(name)
    at = DAYS + more.expovariate(count / (DAYS - first))
    while at < until:
        log += [record(name, a, at) for a in usual]
        at += more.expovariate(count / (DAYS - first))
    if rng.random() < .4:
        needs |= set(job)
        told |= set(job)
        months = rng.choice([[rng.randint(1, 12)], sorted({(rng.randint(1, 3) + 3 * n - 1) % 12 + 1 for n in range(4)}), range(1, 13)])
        day = rng.randint(1, 28)
        when = f"cron({rng.randint(0, 59)} {rng.randint(0, 23)} {day} {','.join(map(str, months)) if len(months) < 12 else '*'} ? *)"
        for n in range(until):
            at = START + timedelta(days=n)
            if n >= first and at.day == day and at.month in months:
                log += [record(name, a, n + .5) for a in job]
        lambda_ = f'''
resource "aws_lambda_function" "{name}" {{
  function_name = "{name}"
  role          = aws_iam_role.{name}.arn
}}
'''
        code += rng.choice([f'''
resource "aws_cloudwatch_event_rule" "{name}" {{
  name                = "{name}"
  schedule_expression = "{when}"
}}
resource "aws_cloudwatch_event_target" "{name}" {{
  rule     = aws_cloudwatch_event_rule.{name}.name
  arn      = "arn:aws:states:us-east-1:{ACCOUNT}:stateMachine:close"
  role_arn = aws_iam_role.{name}.arn
}}
''', lambda_ + f'''
resource "aws_cloudwatch_event_rule" "{name}" {{
  schedule_expression = "{when}"
}}
resource "aws_cloudwatch_event_target" "{name}" {{
  rule = aws_cloudwatch_event_rule.{name}.id
  arn  = aws_lambda_function.{name}.arn
}}
''', lambda_ + f'''
resource "aws_scheduler_schedule" "{name}" {{
  schedule_expression = "{when}"
  flexible_time_window {{
    mode = "OFF"
  }}
  target {{
    arn      = aws_lambda_function.{name}.arn
    role_arn = "arn:aws:iam::{ACCOUNT}:role/scheduler"
  }}
}}
'''])
    if rng.random() < .3:  # something that comes up at no fixed time
        needs |= set(rare)
        every = rng.choice([20, 60, 180, 365])
        at = rng.uniform(0, every)
        while at < until:
            log += [record(name, a, at) for a in rare if at >= first]
            at += every
    if rng.random() < .2:
        s = rng.choice(sorted(SILENT))
        silent = {f"{s}:{a}" for a in SILENT[s]}
    shared = rng.random() < .2
    if shared:
        log += [record(f"{name}-elsewhere", a, d) for d in range(0, until, 9) for a in theirs]
        code += f'output "{name}" {{\n  value = {{ arn = aws_iam_policy.{name}.arn }}\n}}\n'
        told |= set(theirs)
    actions = [*actions, *silent]
    return {"kind": "mixed", "name": name, "needs": needs | silent | (set(theirs) if shared else set()), "told": told | silent,
            "granted": set(actions), "log": log, "code": _code(name, actions, shared) + code}


def tool(where: Path, code: Path, log: Path, trail: Path, tmp: Path) -> dict:
    """Run one version: its verdict per role, and what each role may still do after taking the verified changes, or all of them."""
    out, took = {}, 0.0
    for mode in (["--verified-only"], []):
        copy = tmp / ("sure" if mode else "all")
        shutil.rmtree(copy, ignore_errors=True)
        shutil.copytree(code, copy)
        began = time.perf_counter()
        run = subprocess.run([sys.executable, "-m", "trimguard", "--terraform", copy, "--cloudtrail", log, "--trail", trail, "--account",
                              ACCOUNT, "--out", tmp / "out", "--apply", *mode], env={**os.environ, "PYTHONPATH": str(where)}, cwd=tmp,
                             capture_output=True, text=True)
        took += time.perf_counter() - began
        if run.returncode:
            sys.exit(run.stdout + run.stderr)
        out["sure" if mode else "all"] = copy
        if not mode:
            changes = json.loads((tmp / "out" / "report.json").read_text())["changes"]
            out["waits"] = {c["title"].split(".")[1].split(" ")[0] for c in changes if c.get("wait") and not c["wait"]["ask"]}
            out["tier"] = {c["title"].split(".")[1].split(" ")[0]: c["tier"] for c in changes}
    out["seconds"] = took / 2
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--old", type=Path, required=True)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--each", type=int, default=25)
    p.add_argument("--mixed", type=int, default=0, metavar="N", help="N roles put together by chance, instead of the kinds")
    p.add_argument("--after", type=int, default=0, metavar="DAYS", help="with --mixed: run this version again that many days later")
    p.add_argument("--json", type=Path)
    args = p.parse_args()
    rng, known = random.Random(args.seed), pool()
    works = [workload(k, f"r{i}x{n}", rng, known) for i, k in enumerate(KINDS) for n in range(args.each)]
    if args.mixed:
        works = [mixed(f"m{n}", rng, known, DAYS + args.after) for n in range(args.mixed)]
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        (tmp / "code").mkdir()
        (tmp / "code" / "main.tf").write_text("\n".join(w["code"] for w in works))
        ends = [record("someone", "ec2:DescribeInstances", d) for d in range(0, DAYS + args.after + 1, 5)]
        whole = [e for w in works for e in w["log"]] + ends
        now = (START + timedelta(days=DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
        log = [e for e in whole if e["eventTime"] <= now]
        rng.shuffle(log)
        (tmp / "log.json").write_text(json.dumps({"Records": log}))
        (tmp / "later.json").write_text(json.dumps({"Records": whole}))
        (tmp / "trail.json").write_text(json.dumps({"EventSelectors": [{"ReadWriteType": "All", "IncludeManagementEvents": True}]}))
        seen = defaultdict(set)
        for e in log:
            seen[e["userIdentity"]["sessionContext"]["sessionIssuer"]["arn"].rsplit("/", 1)[-1]].add(
                e["eventSource"].split(".")[0].replace("monitoring", "cloudwatch") + ":" + e["eventName"])
        runs = {}
        late = f"+{args.after} days"
        for n, where, file in (("0.11.0", args.old, "log"), ("this one", HERE, "log"), *([(late, HERE, "later")] if args.after else [])):
            (tmp / n).mkdir()
            runs[n] = tool(where.resolve(), tmp / "code", tmp / f"{file}.json", tmp / "trail.json", tmp / n)
        rows = {}
        projects = {(n, m): Project(r[m], account=ACCOUNT) for n, r in runs.items() for m in ("sure", "all")}
        for w in works:
            for n in ("logs only", *runs):
                row = rows.setdefault((w["kind"], n), Counter())
                useless = w["granted"] - w["needs"]
                if n == "logs only":
                    left = {"sure": seen[w["name"]] & w["granted"]}
                    left["all"], tier = left["sure"], "verified"
                else:
                    who = f"arn:aws:iam::{ACCOUNT}:role/{w['name']}"
                    left = {m: {a for a in w["granted"] if allows(_held(projects[n, m], who), a, "*")} for m in ("sure", "all")}
                    tier = runs[n]["tier"].get(w["name"], "none")
                row["roles"] += 1
                row[tier] += 1
                row["wrong"] += bool(w["needs"] - left["sure"])
                row["wrong, told"] += bool((w["needs"] - left["sure"]) & w["told"])
                row["asked, rightly"] += tier == "review" and bool(w["needs"] - left["all"])
                if n != "logs only" and tier == "review":
                    row["may wait"] += w["name"] in runs[n]["waits"]
                    row["may wait, rightly asked"] += w["name"] in runs[n]["waits"] and bool(w["needs"] - left["all"])
                row["useless"] += len(useless)
                row["gone, sure"] += len(useless - left["sure"])
                row["gone, all"] += len(useless - left["all"])
                row["wrong, all"] += bool(w["needs"] - left["all"])
    head = f"{'':36}{'':11}{'called':>9}{'of these':>10}{'left to':>9}{'useless permissions gone':>27}\n" \
           f"{'workload':36}{'':11}{'safe':>9}{'broken':>10}{'a person':>9}{'safe only':>15}{'with people':>12}"
    what = f"{args.mixed} mixed roles" if args.mixed else f"{args.each} roles of each kind"
    print(f"seed {args.seed}, {what}, {len(log):,} log entries over {DAYS} days\n\n{head}")
    total = defaultdict(Counter)
    for (kind, n), r in rows.items():
        total[n].update(r)
        if not args.mixed:
            _show(kind if n == "logs only" else "", n, r)
    for n, r in total.items():
        _show("all of them" if n == "logs only" else "", n, r)
    if args.mixed:
        print("\nbroken although the code or the kind of log could have warned: " +
              ", ".join(f"{n} {r['wrong, told']}" for n, r in total.items()))
    print("\nwent to a person, and would really have broken something: " +
          ", ".join(f"{n} {r['asked, rightly']} of {r['review']}" for n, r in total.items() if r["review"]))
    if r := total["this one"]:
        print(f"\nof the {r['review']} left to a person, this one says that {r['may wait']} may settle with time or a file; "
              f"{r['may wait, rightly asked']} of those would have broken something today")
    print("\nseconds per run: " + ", ".join(f"{n} {r['seconds']:.1f}" for n, r in runs.items()))
    if args.json:
        args.json.write_text(json.dumps({f"{k} | {n}": dict(r) for (k, n), r in rows.items()}, indent=1))
    return 0


def _show(kind, n, r):
    share = lambda k: f"{100 * r[k] / max(1, r['useless']):.0f}%"
    print(f"{kind:36}{n:11}{r['verified']:>9}{r['wrong']:>10}{r['review']:>9}{share('gone, sure'):>15}{share('gone, all'):>12}")


if __name__ == "__main__":
    sys.exit(main())
