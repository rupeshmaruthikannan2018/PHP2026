"""Two Mondays of the sample GitHub workflow, run for real against emulators.

    python lab/weekly.py --log /tmp/trimguard-lab/cloudtrail.json --work /tmp/trimguard-weekly

The shell steps come straight out of examples/trimguard.yml. Moto stands in for AWS (the
bucket with the logs, the trail, the shop itself, with IAM checks on), a bare folder for
the git server and a tiny web server for GitHub's API. The `uses:` steps are GitHub's own
and are left out. `--log` is the record that lab/run.py made.

Week 1: the workflow opens the clean-up pull request. It is merged and applied.
Then a yearly job that the logs never showed is refused.
Week 2: the workflow opens a second pull request that gives back that one permission.
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import aws_side  # noqa: E402
from run import MOTO, copy_shop, enforce, moto_server, tf  # noqa: E402

VARS = {"AWS_REGION": "us-east-1", "TRAIL_BUCKET": "shop-trail", "TRAIL_NAME": "main", "STATE_BUCKET": "shop-trimguard"}


class GitHub(http.server.BaseHTTPRequestHandler):
    opened: list = []

    def _answer(self, body):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        self._answer([])

    def do_POST(self):
        self.opened.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self._answer({"html_url": f"https://github.test/pull/{len(self.opened)}"})

    def log_message(self, *args):
        pass


def git(folder: Path, *args) -> str:
    who = ["-c", "user.name=lab", "-c", "user.email=lab@localhost"]
    return subprocess.run(["git", "-C", str(folder), *who, *args], check=True, capture_output=True, text=True).stdout


def monday(checkout: Path, scratch: Path, env: dict):
    """Run the `run` steps of the sample workflow in order."""
    shutil.rmtree(scratch, ignore_errors=True)  # every run of a workflow starts on a fresh machine
    steps = yaml.safe_load((HERE.parent / "examples" / "trimguard.yml").read_text())["jobs"]["trim"]["steps"]
    known = {**{f"vars.{k}": v for k, v in VARS.items()}, "github.repository": "shop/infra", "github.token": "t"}
    fill = lambda text: re.sub(r"\$\{\{\s*(.*?)\s*\}\}", lambda m: known[m[1]], text).replace("/tmp/tg", str(scratch))
    for step in steps:
        if "run" not in step or step["name"] == "Install":
            continue
        extra = {k: fill(v) for k, v in (step.get("env") or {}).items()}
        run = subprocess.run(["bash", "-eo", "pipefail", "-c", fill(step["run"])], cwd=checkout, text=True,
                             env={**env, **extra}, capture_output=True)
        print(f"  {step['name']}: " + ("done" if not run.returncode else "FAILED"))
        if run.returncode:
            raise SystemExit(run.stdout[-1500:] + run.stderr[-3000:])


def merge(checkout: Path, branch: str):
    git(checkout, "fetch", "-q", "origin")
    git(checkout, "merge", "-q", "--no-edit", f"origin/{branch}")
    git(checkout, "push", "-q", "origin", "main")
    enforce(False)
    tf(checkout / "infra", "apply", "-auto-approve", "-no-color")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--log", type=Path, required=True)
    p.add_argument("--work", type=Path, default=Path("/tmp/trimguard-weekly"))
    args = p.parse_args()
    shutil.rmtree(args.work, ignore_errors=True)
    checkout, tools = args.work / "checkout", args.work / "bin"
    tools.mkdir(parents=True)
    (tools / "trimguard").write_text(
        f'#!/bin/sh\nPYTHONPATH="{HERE.parent}" exec "{sys.executable}" -m trimguard "$@"\n')
    (tools / "trimguard").chmod(0o755)
    (tools / "terraform").symlink_to(shutil.which(os.environ.get("TRIMGUARD_TERRAFORM", "terraform")))

    server = moto_server()
    web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GitHub)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    env = {**os.environ, "PATH": f"{tools}:{Path(sys.executable).parent}:{os.environ['PATH']}",
           "AWS_ENDPOINT_URL": MOTO, "AWS_ACCESS_KEY_ID": "test", "AWS_SECRET_ACCESS_KEY": "test",
           "AWS_DEFAULT_REGION": "us-east-1", "GITHUB_API_URL": f"http://127.0.0.1:{web.server_port}"}
    try:
        enforce(False)
        infra = copy_shop(checkout / "infra", MOTO)
        tf(infra, "apply", "-auto-approve", "-no-color")
        (checkout / ".gitignore").write_text(".terraform*\n*.tfstate*\n")
        git(checkout, "init", "-q", "-b", "main")
        git(checkout, "add", ".")
        git(checkout, "commit", "-qm", "The shop")
        subprocess.run(["git", "init", "-q", "--bare", str(args.work / "remote.git")], check=True)
        git(checkout, "remote", "add", "origin", str(args.work / "remote.git"))
        git(checkout, "push", "-q", "-u", "origin", "main")

        rec = aws_side.Recorder("", 0)
        shop = aws_side.Shop(MOTO, rec)
        shop.seed()
        s3, trail = shop.root("s3"), shop.root("cloudtrail")
        for bucket in (VARS["TRAIL_BUCKET"], VARS["STATE_BUCKET"]):
            s3.create_bucket(Bucket=bucket)
        trail.create_trail(Name=VARS["TRAIL_NAME"], S3BucketName=VARS["TRAIL_BUCKET"], IsMultiRegionTrail=True)
        trail.put_event_selectors(TrailName=VARS["TRAIL_NAME"], **json.loads((HERE / "trail.json").read_text()))
        log = args.log.read_text().replace("000000000000", shop.account)
        s3.put_object(Bucket=VARS["TRAIL_BUCKET"], Key="AWSLogs/1.json", Body=log.encode())

        print("Week 1")
        monday(checkout, args.work / "week1", env)
        merge(checkout, "trimguard/least-privilege")
        enforce(True)
        rec.now, rec.account = "2026-12-22T06:00:00Z", shop.account
        lost = aws_side.attempt({"job": shop.yearly})["job"] == "denied"
        enforce(False)
        s3.put_object(Bucket=VARS["TRAIL_BUCKET"], Key="AWSLogs/2.json",
                      Body=json.dumps({"Records": rec.events[-1:]}).encode())

        print("Week 2")
        monday(checkout, args.work / "week2", env)
        gave = json.loads((args.work / "week2/restore/report.json").read_text())
        merge(checkout, "trimguard/give-back")
        attacks = shop.attacks()
        enforce(True)
        works = aws_side.attempt({"job": shop.yearly})["job"] == "allowed"
        attacks = aws_side.attempt(attacks)
        enforce(False)
    finally:
        web.shutdown()
        if server:
            server.terminate()
    back = [d["action"] for c in gave["changes"] for d in c["decisions"]]
    checks = {
        "week 1 opened the clean-up pull request": GitHub.opened[0]["head"] == "trimguard/least-privilege",
        "the yearly job was refused after it": lost,
        "week 2 opened a pull request to give it back": "trimguard/give-back" in [x["head"] for x in GitHub.opened[1:]],
        "it gives back that one permission": back == ["dynamodb:DeleteItem"],
        "the yearly job works again": works,
        "every attack is still refused": set(attacks.values()) == {"denied"},
    }
    print()
    for name, ok in checks.items():
        print(f"{'yes' if ok else 'NO ':4}{name}")
    print("\nPASS" if all(checks.values()) else "\nFAIL")
    return 0 if all(checks.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
