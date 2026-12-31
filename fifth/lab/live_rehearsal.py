"""Rehearses live/run.py on Moto, which checks permissions but keeps no event history.

    python lab/live_rehearsal.py [--work DIR]

The history is stood in for by records made from the calls themselves, which arrive late, as
AWS's do. Everything else is the real program. It also breaks the test in six ways, and
checks that it then says FAIL and still leaves nothing in the account.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import aws_side  # noqa: E402
import boto3  # noqa: E402
import run as lab  # noqa: E402

spec = importlib.util.spec_from_file_location("live_run", HERE.parent / "live" / "run.py")
live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(live)
live.SPREAD = 4  # Moto changes permissions at once

DELAY = 6  # seconds before a call shows in the history


def as_aws_words_it(parsed, **kw):
    """Moto refuses every call in XML. AWS answers these services in JSON, with the code where it belongs."""
    error = parsed.get("Error") or {}
    if found := re.search(r"<Code>(.*?)</Code>.*?<Message>(.*?)</Message>", error.get("Message", ""), re.S):
        error["Code"], error["Message"] = found.groups()


class Rehearsal(live.Live):
    fault = os.environ.get("REHEARSE", "")
    simulator = False  # Moto has no policy simulator

    def __init__(self, *args):
        super().__init__(*args)
        self.recorder, self.calls = aws_side.Recorder("123456789012"), []

    def watched(self, client, identity: dict):
        """Records each call the way AWS words it."""
        self.recorder.now = live.datetime.now(live.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        client.meta.events.register("after-call.*.*", as_aws_words_it)
        self.recorder.attach(client, identity)
        client.meta.events.register("after-call.*.*", lambda **kw: self.calls.append((time.monotonic(), len(self.recorder.events))))
        return client

    def as_worker(self, service):
        return self.watched(super().as_worker(service), {
            "type": "IAMUser", "accountId": self.account, "userName": f"{self.name}-worker",
            "arn": f"arn:aws:iam::{self.account}:user/{self.name}-worker"})

    def as_app(self, service):
        role = f"{self.name}-app"
        return self.watched(super().as_app(service), {
            "type": "AssumedRole", "accountId": self.account,
            "arn": f"arn:aws:sts::{self.account}:assumed-role/{role}/{self.name}",
            "sessionContext": {"sessionIssuer": {"type": "Role", "userName": role,
                                                 "arn": f"arn:aws:iam::{self.account}:role/{role}"}}})

    def lookup(self, name, since):
        shown = max((n for at, n in self.calls if at < time.monotonic() - DELAY), default=0)
        if self.fault == "lost record" and name == "PutParameter":
            return []
        return [{"CloudTrailEvent": json.dumps(e)} for e in self.recorder.events[:shown]
                if e["eventName"] == name and e["eventTime"] >= since.strftime("%Y-%m-%dT%H:%M:%SZ")]

    def missing_rights(self, arn):
        return "Moto cannot say what you may do."

    def trimguard(self, *args, write=True):
        before = (self.folder / "main.tf").read_text()
        out = super().trimguard(*args, write=write)
        code = (self.folder / "main.tf").read_text()
        if self.fault == "no trim":  # the tool did nothing
            (self.folder / "main.tf").write_text(before)
        if self.fault == "too much":  # the tool cut a permission it cannot see
            (self.folder / "main.tf").write_text(code.replace('"sqs:SendMessage"', '"sqs:ListQueueTags"'))
        return out


def account_is_empty(admin) -> bool:
    iam = admin.client("iam")
    return (all(u["UserName"] == "admin" for u in iam.list_users()["Users"]) and not iam.list_roles()["Roles"]
            and not admin.client("sqs").list_queues().get("QueueUrls")
            and not admin.client("ssm").describe_parameters()["Parameters"])


def post(url: str, body: bytes = b""):
    urllib.request.urlopen(urllib.request.Request(url, method="POST", data=body, headers={"Content-Type": "text/plain"}),
                           timeout=30)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("localhost", 0))
        return s.getsockname()[1]


def play(work: Path, fault: str, stop: int | None) -> tuple[bool, str]:
    """One run in an account of its own. (did it end as it should, what it said)"""
    port = free_port()
    url, home = f"http://localhost:{port}", work / "home"
    work.mkdir(parents=True)
    env = {**os.environ, "AWS_ENDPOINT_URL": url, "AWS_DEFAULT_REGION": "us-east-1", "REHEARSE": fault,
           "PYTHONPATH": str(HERE.parent), "TF_PLUGIN_CACHE_DIR": str(work.parent / "plugins"),
           "TF_PLUGIN_CACHE_MAY_BREAK_DEPENDENCY_LOCK_FILE": "1"}  # or each run unpacks it again over the one in use
    server = subprocess.Popen([sys.executable, str(HERE / "moto_server.py"), "-p", str(port)], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, env={**env, "MOTO_IAM_LOAD_MANAGED_POLICIES": "true"})
    try:
        lab.wait(f"{url}/moto-api/")
        iam = boto3.client("iam", endpoint_url=url, region_name="us-east-1", aws_access_key_id="test",
                           aws_secret_access_key="test")
        iam.create_user(UserName="admin")
        iam.attach_user_policy(UserName="admin", PolicyArn="arn:aws:iam::aws:policy/AdministratorAccess")
        key = iam.create_access_key(UserName="admin")["AccessKey"]
        env |= {"AWS_ACCESS_KEY_ID": key["AccessKeyId"], "AWS_SECRET_ACCESS_KEY": key["SecretAccessKey"]}
        post(f"{url}/moto-api/reset-auth", b"0")  # permissions are checked from here on
        admin = Account(url, key)

        base = [sys.executable, __file__, "--child", "--home", str(home), "--cache", str(work / "cache")]
        child = subprocess.Popen([*base, "--look" if fault == "only look" else "--yes",
                                  "--patience", "20" if fault in ("lost record", "no trim") else "90", "--pause", "0.5"],
                                 env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        said = ""
        for line in child.stdout:
            said += line
            (work / "log.txt").write_text(said)
            if stop and ("Building" if fault == "closed early" else "Waiting for AWS") in line:
                time.sleep(4)  # well into it
                child.send_signal(stop)
                stop = None
        code = child.wait()
        if fault == "killed":
            said += f"left behind: {not account_is_empty(admin)}\n"
            said += subprocess.run([*base, "--clean"], env=env, capture_output=True, text=True).stdout
        empty = account_is_empty(admin) and not list(home.glob("*/main.tf"))
        said += f"exit code {code}, nothing left: {empty}\n"
        ended = (code == 0) == (fault in ("", "only look")) and ("PASS" in said) == (not fault) and "PASS" not in said
        return ended and empty and EXPECTED[fault] in said, said
    finally:
        server.terminate()


class Account:
    def __init__(self, url: str, key: dict):
        self.client = lambda service: boto3.client(service, endpoint_url=url, region_name="us-east-1",
                                                   aws_access_key_id=key["AccessKeyId"],
                                                   aws_secret_access_key=key["SecretAccessKey"])


# What each run has to say. The empty name is the normal run.
EXPECTED = {
    "": "OK   The thefts are still refused",
    "no trim": "FAIL The thefts are refused by AWS",
    "too much": "FAIL The normal work still runs",
    "lost record": "Missing: PutParameter (0 of 5)",
    "closed early": "The test was interrupted.",
    "interrupted": "The test was interrupted.",
    "killed": "left behind: True",
    "only look": "Nothing was built.",
}


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--work", type=Path, default=Path("/tmp/trimguard-live-lab"))
    p.add_argument("--only", choices=[k or "normal" for k in EXPECTED], action="append")
    args = p.parse_args()
    shutil.rmtree(args.work, ignore_errors=True)
    (args.work / "plugins").mkdir(parents=True)
    # Terraform's plugin is unpacked once, then shared by all runs.
    shutil.copy(HERE.parent / "live" / "setup" / "main.tf", args.work)
    subprocess.run([lab.terraform(), f"-chdir={args.work}", "init"], check=True, stdout=subprocess.DEVNULL,
                   env={**os.environ, "TF_PLUGIN_CACHE_DIR": str(args.work / "plugins")})
    stops = {"closed early": signal.SIGHUP, "interrupted": signal.SIGHUP, "killed": signal.SIGKILL}
    faults = [f for f in EXPECTED if not args.only or (f or "normal") in args.only]
    with ThreadPoolExecutor(3) as pool:
        runs = [pool.submit(play, args.work / (f or "normal").replace(" ", "-"), f, stops.get(f)) for f in faults]
        results = [r.result() for r in runs]
    for fault, (ok, said) in zip(faults, results):
        print(f"{'OK  ' if ok else 'FAIL'} {fault or 'normal run'}")
        if not ok or not fault:
            print(said)
    print("PASS" if all(ok for ok, _ in results) else "FAIL")
    return 0 if all(ok for ok, _ in results) else 1


if __name__ == "__main__":
    if "--child" in sys.argv:
        sys.exit(live.main([a for a in sys.argv[1:] if a != "--child"], Rehearsal))
    sys.exit(main())
