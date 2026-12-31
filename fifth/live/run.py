"""The whole tool on a real AWS account: build, watch, trim, check, repair, remove.

Start it with live/start.sh in AWS CloudShell. It uses the account you are signed in to.

0. It only looks first: who you are, what an earlier run left behind, and Terraform's plan of what would be made.
   Nothing is built until you type "build", and then exactly that plan is built.
1. Terraform builds a user, two roles, two settings and a queue, with too wide permissions.
2. The app does its normal work, and AWS records it in the free event history.
3. TrimGuard reads that history and the Terraform code, and trims the code.
4. The same work and a few thefts are tried before and after, against AWS's own checks.
5. A rare job that breaks is found in the history and given back.
6. Everything is removed, and the account is searched for leftovers.

All names start with trimguard-live-, and the test's identities may only touch those names.
The access key made for the test user stays in this program's memory.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

HERE = Path(__file__).resolve().parent
PREFIX = "trimguard-live-"
REFUSED = {"AccessDenied", "AccessDeniedException"}
NEW_KEY = {"InvalidClientTokenId", "UnrecognizedClientException", "InvalidAccessKeyId"}  # not known everywhere yet
ROUNDS = 5  # of normal work
SPREAD = 90  # seconds AWS gets to spread a changed permission
CALLS = 3000  # requests this program may send to AWS. A normal run needs a few hundred
MAY_BUILD = {"aws_ssm_parameter", "aws_sqs_queue", "aws_iam_user", "aws_iam_user_policy", "aws_iam_role", "aws_iam_role_policy"}
NEEDED = ["iam:CreateUser", "iam:PutUserPolicy", "iam:CreateAccessKey", "iam:CreateRole", "iam:PutRolePolicy", "iam:DeleteUser",
          "iam:DeleteRole", "ssm:PutParameter", "ssm:DeleteParameter", "sqs:CreateQueue", "sqs:DeleteQueue", "cloudtrail:LookupEvents"]
SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)


class Stop(Exception):
    """Something that ends the test, said in words for the person running it."""


PROBLEMS = (Stop, ClientError, BotoCoreError, OSError)


def say(text: str):
    print(f"[{datetime.now():%H:%M:%S}] {text}", flush=True)


def attempt(job) -> str:
    """allowed, refused, or the error in a few words."""
    try:
        job()
        return "allowed"
    except ClientError as err:
        code = err.response["Error"]["Code"]
        return "refused" if code in REFUSED else f"error: {code}"


def until(want: str, job) -> str:
    """Try until AWS answers as wanted, or time is up."""
    end = time.monotonic() + SPREAD
    while (got := attempt(job)) != want and time.monotonic() < end:
        time.sleep(min(3, SPREAD / 5))
    return got


class Live:
    """The test setup of one run. Its folder keeps Terraform's state, so it can always be removed."""

    simulator = True  # the rehearsal has none
    made = ()

    def __init__(self, folder: Path, region: str, cache: Path):
        self.folder, self.region, self.cache = folder, region, cache
        self.id = folder.name
        self.name = PREFIX + self.id
        self.me = boto3.Session(region_name=region)
        self.settings = Config(retries={"mode": "adaptive", "max_attempts": 8})
        self.worker = self.session = self.account = None
        self.sent, self.ending = Counter(), False

    def counted(self, client):
        """No loop here can run up a bill: past the limit nothing more is sent, apart from what removes the setup."""
        def before(model, **kw):
            self.sent[model.service_model.service_name] += 1
            if self.sent.total() > CALLS and not self.ending:
                raise Stop(f"Stopped after {CALLS} requests to AWS, far more than a run needs.")
        client.meta.events.register("before-call.*.*", before)
        return client

    def admin(self, service: str):
        return self.counted(self.me.client(service, config=self.settings))

    def env(self) -> dict:
        """CloudShell renews its keys every few minutes, so each command gets fresh ones."""
        key = self.me.get_credentials().get_frozen_credentials()
        out = {k: v for k, v in os.environ.items() if k not in ("AWS_PROFILE", "AWS_SESSION_TOKEN")}
        out |= {"AWS_ACCESS_KEY_ID": key.access_key, "AWS_SECRET_ACCESS_KEY": key.secret_key, "AWS_REGION": self.region,
                "AWS_DEFAULT_REGION": self.region, "TF_IN_AUTOMATION": "1", "TF_INPUT": "0",
                "TF_DATA_DIR": str(self.cache / f"data-{self.id}")}
        return out | ({"AWS_SESSION_TOKEN": key.token} if key.token else {})

    def tf(self, *args) -> str:
        # In a session of its own, a closing window does not reach it, so it always finishes and notes what it made.
        run = subprocess.Popen([os.environ.get("TRIMGUARD_TERRAFORM", "terraform"), f"-chdir={self.folder}", *args],
                               env=self.env(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        try:
            out, problem = run.communicate()
        except Stop:
            run.communicate()
            raise
        if run.returncode:
            raise Stop(f"terraform {args[0]} failed:\n{problem.strip()[-2500:]}")
        return out

    def trimguard(self, *args, write=True) -> dict:
        out = self.beside("report" if write else "second-opinion")
        run = subprocess.run([sys.executable, "-m", "trimguard", *map(str, args), *(["--apply"] if write else []), "--out", str(out)],
                             env=self.env(), cwd=self.folder.parent, capture_output=True, text=True)
        if run.returncode:
            raise Stop(f"TrimGuard stopped:\n{(run.stdout + run.stderr).strip()[-2500:]}")
        return json.loads((out / "report.json").read_text())

    def beside(self, name: str) -> Path:
        return self.folder.parent / f"{self.id}-{name}"

    # -- the setup ---------------------------------------------------------------------------

    def write(self):
        self.folder.mkdir(parents=True)
        shutil.copy(HERE / "setup" / "main.tf", self.folder)
        (self.folder / "terraform.tfvars").write_text(f'id     = "{self.id}"\nregion = "{self.region}"\n')

    def plan(self) -> list[str]:
        """What Terraform would make. Reads the account and changes nothing."""
        self.tf("init", "-no-color")
        self.tf("plan", "-no-color", "-out=first.plan")
        rows = [r for r in json.loads(self.tf("show", "-json", "first.plan"))["resource_changes"] if r["mode"] == "managed"]
        odd = [r["address"] for r in rows if r["type"] not in MAY_BUILD or r["change"]["actions"] != ["create"]]
        if odd or not rows:
            raise Stop(f"The plan is not what this test may do: {', '.join(odd) or 'it is empty'}. Nothing was built.")
        return [f"{r['type']}  {r['change']['after'].get('name')}" for r in rows]

    def build(self):
        """Exactly the plan that was shown."""
        self.tf("apply", "-auto-approve", "-no-color", "first.plan")

    def missing_rights(self, arn: str) -> str:
        """What AWS says your own sign-in may not do, as far as it answers that."""
        if arn.endswith(":root"):
            return "You are signed in as the root user. It works, but a user or role made for tests is safer."
        parts = arn.split(":")
        if parts[5].startswith("assumed-role/"):
            found = [r["Arn"] for page in self.admin("iam").get_paginator("list_roles").paginate() for r in page["Roles"]
                     if r["RoleName"] == parts[5].split("/")[1]]
            arn = found[0] if found else arn
        try:
            answer = self.admin("iam").simulate_principal_policy(PolicySourceArn=arn, ActionNames=NEEDED)["EvaluationResults"]
        except (ClientError, BotoCoreError, NotImplementedError) as err:
            return f"Whether you may do all of it could not be asked ({type(err).__name__})."
        lacking = [r["EvalActionName"] for r in answer if r["EvalDecision"] != "allowed"]
        return f"AWS says you may not: {', '.join(lacking)}. The test would stop there." if lacking else "AWS says you may do all of it."

    def export(self) -> Path:
        """What the account itself says about the test's identities. Others are not written down."""
        doc = {k: [] for k in ("RoleDetailList", "UserDetailList", "GroupDetailList", "Policies")}
        for page in self.admin("iam").get_paginator("get_account_authorization_details").paginate():
            for k in doc:
                doc[k] += [x for x in page.get(k, []) if self.name in x["Arn"]]
        path = self.beside("live-account.json")
        path.write_text(json.dumps(doc, default=str))
        return path

    def apply(self):
        self.tf("init", "-no-color")
        self.tf("apply", "-auto-approve", "-no-color")

    def sign_in(self):
        """Act as the test user, then as the app role."""
        self.account = self.admin("sts").get_caller_identity()["Account"]
        key = self.admin("iam").create_access_key(UserName=f"{self.name}-worker")["AccessKey"]
        self.worker = boto3.Session(key["AccessKeyId"], key["SecretAccessKey"], region_name=self.region)
        end = time.monotonic() + SPREAD
        while True:
            try:
                return self.enter()
            except ClientError as err:
                if err.response["Error"]["Code"] not in NEW_KEY | REFUSED or time.monotonic() > end:
                    raise
                time.sleep(4)

    def as_worker(self, service: str):
        return self.counted(self.worker.client(service, config=self.settings))

    def as_app(self, service: str):
        return self.counted(self.session.client(service, config=self.settings))

    def assume(self, role: str) -> dict:
        return self.as_worker("sts").assume_role(RoleArn=f"arn:aws:iam::{self.account}:role/{self.name}-{role}",
                                                 RoleSessionName=self.name)["Credentials"]

    def enter(self):
        c = self.assume("app")
        self.session = boto3.Session(c["AccessKeyId"], c["SecretAccessKey"], c["SessionToken"], region_name=self.region)

    # -- what happens in it ------------------------------------------------------------------

    def queue(self) -> str:
        return self.admin("sqs").get_queue_url(QueueName=f"{self.name}-jobs")["QueueUrl"]

    def work(self) -> dict:
        """Normal work. {words: (job, the name AWS records it under, or None when the free history leaves it out)}"""
        config, queue = f"/{self.name}/config", self.queue()
        return {
            "worker takes on the app role": (self.enter, "AssumeRole"),
            "app reads its setting": (lambda: self.as_app("ssm").get_parameter(Name=config), "GetParameter"),
            "app saves its setting": (lambda: self.as_app("ssm").put_parameter(
                Name=config, Value=secrets.token_hex(4), Type="String", Overwrite=True), "PutParameter"),
            "app sets the queue's waiting time": (lambda: self.as_app("sqs").set_queue_attributes(
                QueueUrl=queue, Attributes={"VisibilityTimeout": "30"}), "SetQueueAttributes"),
            "app checks the queue (free history omits it)": (lambda: self.as_app("sqs").get_queue_attributes(
                QueueUrl=queue, AttributeNames=["ApproximateNumberOfMessages"]), None),
            "app sends a job (free history omits it)": (lambda: self.as_app("sqs").send_message(
                QueueUrl=queue, MessageBody="hello"), None),
        }

    def attacks(self) -> dict:
        """What a thief would try with the same keys. Harmless here: only the test's own things are touched."""
        secret, queue = f"/{self.name}/secret", self.queue()
        return {
            "app reads the secret": lambda: self.as_app("ssm").get_parameter(Name=secret),
            "app empties the queue": lambda: self.as_app("sqs").purge_queue(QueueUrl=queue),
            "app gives another role more rights": self.escalate,
            "worker takes on the other role": lambda: self.assume("spare"),
            "worker reads the secret": lambda: self.as_worker("ssm").get_parameter(Name=secret),
        }

    def escalate(self):
        role, name = f"{self.name}-spare", "added-by-the-app"
        policy = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sts:GetCallerIdentity", "Resource": "*"}]}
        self.as_app("iam").put_role_policy(RoleName=role, PolicyName=name, PolicyDocument=json.dumps(policy))
        self.admin("iam").delete_role_policy(RoleName=role, PolicyName=name)

    def rare(self):
        """A job too rare to be in the history when the permissions are trimmed."""
        self.as_app("ssm").get_parameter_history(Name=f"/{self.name}/config")

    # -- the event history ---------------------------------------------------------------------

    def lookup(self, name: str, since: datetime) -> list[dict]:
        """Records of one kind of call. AWS allows two requests a second, which the client's retries respect."""
        pages = self.admin("cloudtrail").get_paginator("lookup_events").paginate(
            LookupAttributes=[{"AttributeKey": "EventName", "AttributeValue": name}], StartTime=since)
        return [{"CloudTrailEvent": e["CloudTrailEvent"]} for page in pages for e in page["Events"]]

    def history(self, expected: Counter, since: datetime, refused: bool, patience: int) -> list[dict]:
        """Wait until AWS shows every call this test made. It usually takes about five minutes."""
        end, told = time.monotonic() + patience, None
        while True:
            events, seen = [], Counter()
            for name in expected:
                for event in self.lookup(name, since):
                    record = json.loads(event["CloudTrailEvent"])
                    if self.name in json.dumps(record.get("userIdentity", {})):
                        events.append(event)
                        seen[name] += bool(record.get("errorCode")) is refused
            have = sum(min(seen[n], expected[n]) for n in expected)
            if have == expected.total():
                return events
            if time.monotonic() > end:
                missing = ", ".join(f"{n} ({seen[n]} of {expected[n]})" for n in expected if seen[n] < expected[n])
                raise Stop(f"AWS did not show every recorded call in {patience // 60} minutes. Missing: {missing}.")
            if have != told:
                say(f"  AWS shows {have} of {expected.total()} calls so far. Press Enter now and then to keep CloudShell open")
                told = have
            time.sleep(min(20, patience / 20))

    # -- the end -------------------------------------------------------------------------------

    def remove(self):
        """Take away the test user's key, let Terraform remove what it built, then search the account."""
        self.ending = True
        iam, user = self.admin("iam"), f"{self.name}-worker"
        try:
            for key in iam.list_access_keys(UserName=user)["AccessKeyMetadata"]:
                iam.delete_access_key(UserName=user, AccessKeyId=key["AccessKeyId"])
        except iam.exceptions.NoSuchEntityException:
            pass  # stopped before the user was made
        self.tf("init", "-no-color")
        self.tf("destroy", "-auto-approve", "-no-color")
        for _ in range(25):  # a deleted queue can stay in the list for a minute
            if not (left := self.leftovers()):
                shutil.rmtree(self.folder)
                shutil.rmtree(self.cache / f"data-{self.id}", ignore_errors=True)
                return
            time.sleep(4)
        raise Stop("Still in the account: " + ", ".join(left))

    def leftovers(self, name: str = "") -> list[str]:
        name = name or self.name
        iam = self.admin("iam")
        names = [u["UserName"] for page in iam.get_paginator("list_users").paginate() for u in page["Users"]]
        names += [r["RoleName"] for page in iam.get_paginator("list_roles").paginate() for r in page["Roles"]]
        names += self.admin("sqs").list_queues(QueueNamePrefix=name).get("QueueUrls", [])
        names += [p["Name"] for p in self.admin("ssm").get_parameters_by_path(Path=f"/{name}")["Parameters"]]
        return [n for n in names if name in n]


def test(live: Live, patience: int, pause: float) -> dict:
    """Everything between building and removing. {check: passed}"""
    checks, table = {}, {}

    def check(name: str, ok, detail=""):
        checks[name] = bool(ok)
        say(f"  {'OK  ' if ok else 'FAIL'} {name}{f' ({detail})' if detail else ''}")

    def all_are(want: str, results: dict) -> tuple[bool, str]:
        return (all(v == want for v in results.values()),
                ", ".join(f"{n}: {v}" for n, v in results.items() if v != want))

    say("Building the test setup ...")
    live.build()
    inventory = live.tf("state", "list").split()
    live.sign_in()
    say("Doing the normal work ...")
    jobs = live.work()
    table["work before"] = {n: until("allowed", job) for n, (job, _) in jobs.items()}
    check("The app works with the wide permissions", *all_are("allowed", table["work before"]))
    if not all(checks.values()):
        raise Stop("The app cannot do its work, so there is nothing to compare.")
    time.sleep(pause)
    since, expected = datetime.now(timezone.utc), Counter()
    for _ in range(ROUNDS):
        for job, recorded in jobs.values():
            job()
            expected.update([recorded] if recorded else [])
        time.sleep(pause)

    say("Waiting for AWS to show the recorded calls ...")
    events = live.history(expected, since, False, patience)
    log = live.beside("history.json")
    log.write_text(json.dumps({"Events": events}))
    check("Every recorded call came back from AWS", events, f"{len(events)} events")

    # Only now, so that the thefts are not in the record as normal use.
    table["attacks before"] = {n: attempt(job) for n, job in live.attacks().items()}
    check("The thefts work with the wide permissions", *all_are("allowed", table["attacks before"]))

    say("Trimming ...")
    state, first = live.beside("state.json"), live.beside("first.json")
    state.write_text(live.tf("show", "-json"))
    common = ["--terraform", live.folder, "--cloudtrail", log, "--state", state, "--min-days", 0, "--region", live.region]
    if live.simulator:
        try:
            asked = live.trimguard(*common, "--aws-check", write=False)["changes"]
            check("AWS's own policy simulator agrees with the trim", not any(c["blocked"] for c in asked))
        except Stop as err:
            check("AWS's own policy simulator agrees with the trim", False, str(err)[-300:])
    report = live.trimguard(*common, "--evidence", live.export(), "--terraform-plan")
    check("The code and the live account say the same", not any("the live account" in r or "in the live" in r
                                                              for c in report["changes"] for r in c["review"]))
    first.write_text(json.dumps(report))
    check("Terraform's plan changes only the permissions", report["terraform_plan"]["ok"])
    trimmed = datetime.now(timezone.utc)
    live.apply()

    say("Trying the same things again ...")
    check("A job that was never seen is now refused", until("refused", live.rare) == "refused")
    table["attacks after"] = {n: until("refused", job) for n, job in live.attacks().items()}
    check("The thefts are refused by AWS", *all_are("refused", table["attacks after"]))
    table["work after"] = {n: until("allowed", job) for n, (job, _) in jobs.items()}
    check("The normal work still runs", *all_are("allowed", table["work after"]))
    for kind in ("work", "attacks"):
        print(f"\n  {'':46}{'before':>9}{'after':>9}")
        for name, before in table[f"{kind} before"].items():
            print(f"  {name:46}{before:>9}{table[f'{kind} after'][name]:>9}")
    print(flush=True)

    # The refused thefts are in the history too. Which refusal was real work is a person's call;
    # here it is the rare job, so only its records are read.
    say("Repairing the rare job from AWS's record of its refusal ...")
    log.write_text(json.dumps({"Events": live.history(Counter(["GetParameterHistory"]), trimmed, True, patience)}))
    live.trimguard(*common, "--restore", first)
    live.apply()
    check("The rare job works again", until("allowed", live.rare) == "allowed")
    check("The thefts are still refused", *all_are("refused", {n: attempt(job) for n, job in live.attacks().items()}))
    live.made = inventory
    return checks


def clean(home: Path, cache: Path):
    folders = [f.parent for f in sorted(home.glob("*/main.tf"))]
    for folder in folders:
        lines = (folder / "terraform.tfvars").read_text().splitlines()
        settings = dict(line.replace('"', "").replace(" ", "").split("=") for line in lines)
        say(f"Removing {PREFIX}{folder.name} ...")
        Live(folder, settings["region"], cache).remove()
    say("Everything is removed." if folders else "Nothing to remove.")


def look(live: Live, who: dict) -> bool:
    """Everything a person should see before anything is made. Only reads."""
    print(f"""Only looking. Nothing is made yet.
  AWS account  {who['Account']}, region {live.region}
  Signed in as {who['Arn']}
""", flush=True)
    live.write()
    try:
        rows, rights = live.plan(), live.missing_rights(who["Arn"])
        old = [n for n in live.leftovers(PREFIX) if live.name not in n]
    except (*PROBLEMS, NotImplementedError) as err:
        shutil.rmtree(live.folder, ignore_errors=True)
        say(f"{err}\nNothing was built.")
        return False
    print("It would make these, and remove them at the end:")
    print("\n".join(f"  {r}" for r in rows))
    print(f"""{rights}
It reads: the event history of its own calls, the names of roles, users and queues, and the policies of its own identities.
Cost: none of these things has a price of its own at this size. SQS includes a million free requests a month, and this program
      stops by itself after {CALLS}. AWS budgets are updated only a few times a day, so they could not stop a test this short.
Time: 10 to 30 minutes, mostly waiting for AWS to show its records.
Use an account for tests, not one that runs something people depend on.""")
    if old:
        print(f"An earlier run left something behind: {', '.join(old)}. Remove it first with --clean.")
    return True


def interrupted(number, frame):
    raise Stop("The test was interrupted.")


def main(argv=None, make=Live) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--clean", action="store_true", help="only remove what an interrupted run left behind")
    p.add_argument("--look", action="store_true", help="only look and show the plan, build nothing")
    p.add_argument("--yes", action="store_true", help="do not ask before building")
    p.add_argument("--region", default="us-east-1")
    p.add_argument("--home", type=Path, default=Path.home() / "trimguard-live", help="where state and reports are kept")
    p.add_argument("--cache", type=Path, default=Path("/tmp/trimguard-tools/providers"), help="space for Terraform's plugins")
    p.add_argument("--patience", type=int, default=20 * 60, help="seconds to wait for AWS to show its records")
    p.add_argument("--pause", type=float, default=5, help="seconds between rounds of work")
    args = p.parse_args(argv)
    args.home, args.cache = args.home.resolve(), args.cache.resolve()
    args.cache.mkdir(parents=True, exist_ok=True)
    try:
        who = boto3.client("sts", region_name=args.region).get_caller_identity()
    except (BotoCoreError, ClientError) as err:
        say(f"You are not signed in to AWS here. Run this in AWS CloudShell. ({err})")
        return 2
    if args.clean:
        try:
            clean(args.home, args.cache)
            return 0
        except PROBLEMS as err:
            say(str(err))
            return 1
    live = make(args.home / f"{datetime.now():%m%d%H%M}{secrets.token_hex(2)}", args.region, args.cache)
    if not look(live, who):
        return 1
    if args.look or not args.yes and input('Build it now? Type build: ').strip().lower() != "build":
        shutil.rmtree(live.folder)
        print("Nothing was built.")
        return 0 if args.look else 2
    for number in SIGNALS:
        signal.signal(number, interrupted)
    checks, problems = {}, []
    try:
        checks = test(live, args.patience, args.pause)
    except PROBLEMS as err:
        problems.append(str(err))
        say(problems[-1])
    for number in SIGNALS:
        signal.signal(number, signal.SIG_IGN)  # nothing may cut the removal short
    say("Removing the test setup ...")
    try:
        live.remove()
        say("  OK   Everything is removed, and a search of the account finds nothing left")
    except PROBLEMS as err:
        problems.append(f"{err}\nRun this to remove the rest: bash {HERE / 'start.sh'} --clean")
        say(problems[-1])
    passed = not problems and bool(checks) and all(checks.values())
    record = {"passed": passed, "checks": checks, "problems": problems, "made": list(live.made), "removed": not live.folder.exists(),
              "requests to AWS": dict(live.sent), "ended": f"{datetime.now(timezone.utc):%Y-%m-%dT%H:%M:%SZ}"}
    live.beside("result.json").write_text(json.dumps(record, indent=1))
    print(f"\nSent {live.sent.total()} requests to AWS, not counting Terraform's: " + ", ".join(f"{k} {v}" for k, v in live.sent.items()))
    print(f"\n{'PASS' if passed else 'FAIL'}: TrimGuard on AWS account {who['Account']}. Reports are in {args.home}.")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
