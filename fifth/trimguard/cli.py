"""Command line."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import yaml

from . import __version__, pr, report, restore
from .engine import Inputs, run
from .refine import Settings
from .tfverify import tidy


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="trimguard", description="Remove cloud permissions nobody uses, with proof.")
    p.add_argument("--version", action="version", version=__version__)
    g = p.add_argument_group("what to read")
    g.add_argument("--terraform", type=Path, help="Terraform folder")
    g.add_argument("--cloudtrail", type=Path, help="CloudTrail file or folder (.json, .json.gz, .jsonl)")
    g.add_argument("--state", type=Path, help="output of `terraform show -json`, for real names and ARNs")
    g.add_argument("--trail", type=Path, help="output of `aws cloudtrail get-event-selectors`")
    g.add_argument("--history", type=Path, help="file that remembers usage between runs, so evidence can be older "
                                                "than your log retention. Created when missing")
    g.add_argument("--last-accessed", type=Path, help="JSON: role ARN to its service last-accessed details")
    g.add_argument("--k8s", type=Path, help="folder with Kubernetes YAML")
    g.add_argument("--k8s-audit", type=Path, help="Kubernetes audit log (JSON lines)")
    g.add_argument("--audit-policy", type=Path, help="the API server's audit policy file")
    g = p.add_argument_group("how to judge")
    g.add_argument("--config", type=Path, help="YAML with min_days, keep_actions, keep_principals, sensitive")
    g.add_argument("--min-days", type=float, help="log history needed before a change counts as verified (90)")
    g.add_argument("--keep-resources", action="store_true", help="only remove actions, never narrow resources")
    g.add_argument("--policy-dir", type=Path, action="append", default=[], help="extra Rego rules")
    g.add_argument("--account", default="", help="AWS account id, if the logs hold more than one")
    g.add_argument("--region", default="")
    g.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    g = p.add_argument_group("what to do")
    g.add_argument("--out", type=Path, default=Path("trimguard-out"), help="folder for the report and the patch")
    g.add_argument("--terraform-plan", action="store_true", help="also check the result with `terraform plan`")
    g.add_argument("--apply", action="store_true", help="write the changes into your files")
    g.add_argument("--restore", type=Path, metavar="REPORT_JSON", help="after a merge: find calls refused since that "
                   "report (or a folder of them) was made, and give back only those permissions")
    g.add_argument("--open-pr", metavar="OWNER/REPO", help="push a branch and open a draft pull request "
                                                           "(needs GITHUB_TOKEN)")
    g.add_argument("--base", default="main", help="branch the pull request goes into")
    g.add_argument("--verified-only", action="store_true", help="leave out changes that need a person's judgement")
    g.add_argument("--fail-on-findings", action="store_true", help="exit 3 when unused permissions were found (for CI)")
    return p


def _settings(args) -> Settings:
    raw = (yaml.safe_load(args.config.read_text()) or {}) if args.config else {}
    unknown = set(raw) - {"min_days", "narrow_resources", "max_resources", "keep_actions", "keep_principals",
                          "sensitive", "forget_days"}
    if unknown:
        raise ValueError(f"{args.config}: unknown settings {', '.join(sorted(unknown))}")
    s = Settings(**raw)
    if args.min_days is not None:
        s.min_days = args.min_days
    if args.keep_resources:
        s.narrow_resources = False
    return s


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if not args.terraform and not args.k8s:
        print("Give at least --terraform or --k8s. See trimguard --help.", file=sys.stderr)
        return 2
    if args.restore and not (args.terraform and args.cloudtrail):
        print("--restore needs --terraform and --cloudtrail.", file=sys.stderr)
        return 2
    for name in ("restore", "terraform", "cloudtrail", "state", "trail", "last_accessed", "k8s", "k8s_audit",
                 "audit_policy", "config"):
        path = getattr(args, name)
        if path and not path.exists():
            print(f"{path} does not exist.", file=sys.stderr)
            return 2
    try:
        return _work(args)
    except (RuntimeError, ValueError, OSError) as err:
        print(f"Stopped: {err}", file=sys.stderr)
        return 1


def _work(args) -> int:
    say = lambda m: print(m, file=sys.stderr)
    inputs = Inputs(
        terraform=args.terraform, cloudtrail=args.cloudtrail, manifests=args.k8s, k8s_audit=args.k8s_audit,
        state=args.state, trail=args.trail, history=args.history, audit_policy=args.audit_policy,
        last_accessed=args.last_accessed, policy_dirs=args.policy_dir, account=args.account, region=args.region,
        workers=args.workers, settings=_settings(args), verified_only=args.verified_only)
    result = restore.run(inputs, args.restore, say) if args.restore else run(inputs, say)
    tidy(result)
    base = pr.repo_root(result.root)
    if not all(Path(f).is_relative_to(base) for f in result.files):
        base = Path(os.path.commonpath([base, *result.files]))
    plan = None
    if args.terraform_plan and args.terraform:
        from .tfverify import check
        plan = check(result, base=base)
        say("Terraform plan agrees" if plan["ok"] else "Terraform plan disagrees: " + "; ".join(plan["problems"]))
    args.out.mkdir(parents=True, exist_ok=True)
    diff = pr.patch(result, base)
    (args.out / "changes.patch").write_text(diff, encoding="utf-8")
    (args.out / "pull-request.md").write_text(pr.body(result, base), encoding="utf-8")
    data = report.data(result, base, diff, plan)
    (args.out / "report.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    if args.restore:
        say(f"What to give back: {args.out / 'pull-request.md'}")
    else:
        (args.out / "report.html").write_text(report.html(data), encoding="utf-8")
        (args.out / "report.sarif").write_text(json.dumps(report.sarif(data, __version__), indent=1), encoding="utf-8")
        say(f"Report: {args.out / 'report.html'}")
    if plan and not plan["ok"]:
        say("Nothing was applied or pushed.")
        return 1
    if args.apply:
        for f, text in result.files.items():
            Path(f).write_text(text, encoding="utf-8")
        say(f"Updated {len(result.files)} files")
    if args.open_pr:
        if not result.files:
            say("Nothing to change, so no pull request was opened")
        else:
            token = os.environ.get("GITHUB_TOKEN")
            if not token:
                raise RuntimeError("set GITHUB_TOKEN to open a pull request")
            say("Pull request: " + pr.open_pull_request(result, args.open_pr, token, args.base))
    return 3 if args.fail_on_findings and result.files else 0


if __name__ == "__main__":
    sys.exit(main())
