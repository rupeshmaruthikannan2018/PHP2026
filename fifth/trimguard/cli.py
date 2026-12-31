"""Command line."""
from __future__ import annotations

import argparse
import json
import os
import sys
import webbrowser
from pathlib import Path

import yaml

from . import __version__, advice, guard, logs, opa, others, owners, pr, receipt, report, restore, start, support, textfile
from .engine import CLOUDS, Inputs, run
from .refine import Settings
from .tfmodel import ENDINGS
from .tfverify import tidy


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="trimguard", description="Remove cloud permissions nobody uses, with proof.", usage="trimguard FOLDER [options]",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog="""examples:
  trimguard --demo                          try it on a built-in example
  trimguard .                               check the code and logs in this folder
  trimguard . --only 1,4 --apply            write changes 1 and 4 into your files
  trimguard . --verified-only --apply       write only what passed every check
  trimguard --undo trimguard-out            take the last --apply back
  trimguard . --guard main                  say what access this branch adds compared with main
  trimguard . --quarantine                  switch off identities nobody uses, without deleting them""")
    p.add_argument("--version", action="version", version=__version__)
    g = p.add_argument_group("start here")
    g.add_argument("folder", nargs="*", type=Path, metavar="FOLDER", help="code, logs and settings in any mix. TrimGuard "
                   "looks inside the files to tell what they are; the options below name them one by one instead")
    g.add_argument("--demo", action="store_true", help="copy a small example to ./trimguard-demo and check that")
    g.add_argument("--setup", action="store_true", help="fetch the one extra program needed, Open Policy Agent")
    g.add_argument("--logs-help", action="store_true", help="show how to get the logs out of each cloud")
    g.add_argument("--support", action="store_true", help="show what the checks cover for each cloud, and what they do not")
    g = p.add_argument_group("what to read")
    g.add_argument("--cloud", default="auto", metavar="NAME", help="aws, gcp, azure, kubernetes, all, or several with "
                   "commas. The default, auto, takes every cloud there are logs for")
    g.add_argument("--terraform", type=Path, help="Terraform folder")
    g.add_argument("--logs", type=Path, action="append", default=[], help="log file or folder of any cloud; the "
                   "content tells which. Can be given more than once")
    g.add_argument("--evidence", type=Path, action="append", default=[], help="JSON a cloud's own tool printed: "
                   "Google policy insights, IAM policy, enabled services or testable permissions, or Azure diagnostic "
                   "settings. Can be given more than once")
    g.add_argument("--cloudtrail", type=Path, help="CloudTrail file or folder (.json, .json.gz, .jsonl)")
    g.add_argument("--state", type=Path, help="output of `terraform show -json`, for real names and ARNs")
    g.add_argument("--trail", type=Path, help="output of `aws cloudtrail get-event-selectors`")
    g.add_argument("--history", type=Path, help="file that remembers usage between runs, so evidence can be older "
                                                "than your log retention. Created when missing")
    g.add_argument("--last-accessed", type=Path, help="JSON: role ARN to its service last-accessed details")
    g.add_argument("--k8s", type=Path, help="folder with Kubernetes YAML")
    g.add_argument("--k8s-audit", type=Path, help="Kubernetes audit log (JSON lines)")
    g.add_argument("--render", action="store_true", help="write out Helm charts and Kustomize folders with helm and kubectl first. "
                   "What they make is judged, and has to be changed by hand")
    g.add_argument("--values", type=Path, action="append", default=[], metavar="FILE", help="with --render: a Helm values file")
    g.add_argument("--namespace", default="", help="with --render: the namespace Helm installs into")
    g.add_argument("--needs", action="append", default=[], metavar="NAME=FILE", help="what the program behind an identity is known "
                   "to need: an IAM policy, what iam-policy-autopilot printed, or one permission per line. It can stop a removal, "
                   "never cause one")
    g.add_argument("--audit-policy", type=Path, help="the API server's audit policy file")
    g = p.add_argument_group("how to judge")
    g.add_argument("--config", type=Path, help="YAML settings, such as min_days, keep_actions, keep_principals, "
                   "sensitive, sensitive_tags, admin_ports, public_ports, accept")
    g.add_argument("--min-days", type=float, help="log history needed before a change counts as verified (90)")
    g.add_argument("--aws-check", action="store_true", help="also ask the AWS policy simulator whether logged requests still work. "
                   "Free and read-only, but it sends the old and new policies to the account your aws command is signed in to")
    g.add_argument("--keep-unsure", action="store_true", help="keep AWS permissions that only a wildcard grants and that no log can "
                   "show. More changes then need nobody's judgement")
    g.add_argument("--keep-resources", action="store_true", help="only remove actions, never narrow resources")
    g.add_argument("--policy-dir", type=Path, action="append", default=[], help="extra Rego rules")
    g.add_argument("--account", default="", help="AWS account id, if the logs hold more than one")
    g.add_argument("--project", default="", help="Google Cloud project id, if neither code nor logs settle it")
    g.add_argument("--region", default="")
    g.add_argument("--var-file", type=Path, action="append", default=[], metavar="FILE", help="a .tfvars file for one place this "
                   "code runs in, such as test or production. Repeat it for each. Without it, those beside the code are used")
    g.add_argument("--workspace", action="append", default=[], metavar="NAME", help="a Terraform workspace this code runs in. "
                   "Repeat it for each")
    g.add_argument("--workers", type=int, default=os.cpu_count() or 1)
    g = p.add_argument_group("advice (optional, never used for a decision)")
    g.add_argument("--advice", metavar="URL", help="ask a language model which removed permissions a rare job "
                   "may need, for example at http://localhost:11434/v1 for Ollama. It can only pick "
                   "from a list and has to pass an exam first. The key comes from TRIMGUARD_AI_KEY")
    g.add_argument("--advice-model", default="", help="name of the model at that address")
    g = p.add_argument_group("what to do")
    g.add_argument("--out", type=Path, default=Path("trimguard-out"), help="folder for the report and the patch")
    g.add_argument("--terraform-plan", action="store_true", help="also check the result with `terraform plan`")
    g.add_argument("--fix", action="append", default=[], metavar="RULE", help="also repair misconfigurations: rule names "
                   "from the report with commas, or all. Each one names what may stop working and needs your judgement")
    g.add_argument("--open", action="store_true", help="open the report in the browser")
    g.add_argument("--only", action="append", default=[], metavar="N,N", help="make only these changes: numbers from the "
                   "report such as 1,4-6, or a part of a name")
    g.add_argument("--skip", action="append", default=[], metavar="N,N", help="make all changes but these")
    g.add_argument("--reject", action="append", default=[], metavar="N,N", help="do not make these changes, and remember it: they "
                   "stay away until the logs are newer. Needs --why. Kept in trimguard-decisions.yaml beside the code")
    g.add_argument("--approve", action="append", default=[], metavar="N,N", help="note that somebody agreed to these changes")
    g.add_argument("--why", default="", help="the reason for --reject or --approve")
    g.add_argument("--by", default="", metavar="NAME", help="who decided it. The default is the name git knows")
    g.add_argument("--until", default="", metavar="DATE", help="offer a rejected change again when the logs reach this day")
    g.add_argument("--sign", type=Path, metavar="KEY", help="sign the receipt of this run with your SSH key (ssh-keygen)")
    g.add_argument("--check-receipt", type=Path, metavar="OUT", help="say whether the receipt in OUT still fits the code and results")
    g.add_argument("--signers", type=Path, metavar="FILE", help="with --check-receipt: the people whose signature counts, one "
                   "\"name key\" per line, as in an SSH allowed_signers file")
    g.add_argument("--undo", type=Path, metavar="OUT", help="take back the last --apply. OUT is the folder of its report")
    g.add_argument("--quarantine", action="store_true", help="also switch off identities that nobody used at all, without "
                   "deleting them (AWS roles and users, Google service accounts). Needs your judgement")
    g.add_argument("--guard", metavar="OLD", help="for pull requests: compare FOLDER with an older version, a branch, commit "
                   "or folder, and list the access, attack routes and risky settings it adds. Needs no logs")
    g.add_argument("--apply", action="store_true", help="write the changes into your files")
    g.add_argument("--restore", type=Path, metavar="REPORT_JSON", help="after a merge: find calls refused since that "
                   "report (or a folder of them) was made, and give back only those permissions")
    g.add_argument("--open-pr", metavar="OWNER/REPO", help="push a branch and open a draft pull request "
                                                           "(needs GITHUB_TOKEN)")
    g.add_argument("--base", default="main", help="branch the pull request goes into")
    g.add_argument("--verified-only", action="store_true", help="leave out changes that need a person's judgement")
    g.add_argument("--fail-on-findings", action="store_true", help="exit 3 when unused permissions were found, or with "
                   "--guard when something should be settled before merging (for CI)")
    return p


def _settings(args) -> Settings:
    raw = (yaml.safe_load(textfile.read(args.config)) or {}) if args.config else {}
    unknown = set(raw) - {"min_days", "min_active_days", "narrow_resources", "max_resources", "keep_unsure", "keep_actions",
                          "keep_principals", "sensitive", "forget_days", "accept", "admin_ports", "public_ports",
                          "sensitive_tags", "keep_tags"}
    if unknown:
        raise ValueError(f"{args.config}: unknown settings {', '.join(sorted(unknown))}")
    s = Settings(**raw)
    if args.min_days is not None:
        s.min_days = args.min_days
    if args.keep_unsure:
        s.keep_unsure = True
    if args.keep_resources:
        s.narrow_resources = False
    return s


def _clouds(args) -> tuple:
    """The clouds to look at, in a fixed order."""
    names = {n.strip().lower() for n in args.cloud.split(",") if n.strip()}
    names = {{"google": "gcp", "k8s": "kubernetes"}.get(n, n) for n in names}
    unknown = names - {*CLOUDS, "all", "auto"}
    if unknown or not names:
        raise ValueError(f"--cloud does not know {', '.join(sorted(unknown)) or 'an empty name'}. Choose from "
                         f"{', '.join(CLOUDS)}, all or auto")
    return CLOUDS if names & {"all", "auto"} else tuple(c for c in CLOUDS if c in names)


def _route(args, clouds, say) -> dict:
    """Which log files belong to which cloud."""
    found, unknown = logs.sort(args.logs)
    if unknown:
        say(f"{len(unknown)} files hold no log this tool knows, such as {unknown[0]}")
    for cloud in sorted(set(found) - set(clouds)):
        say(f"Leaving out {len(found[cloud])} {cloud} log files, because --cloud does not name {cloud}")
    given = {"aws": args.cloudtrail, "kubernetes": args.k8s_audit}
    for cloud, flag in (("aws", "--cloudtrail"), ("kubernetes", "--k8s-audit")):
        if given[cloud] and cloud in found:
            raise ValueError(f"--logs and {flag} both hold {cloud} logs. Give them all with --logs")
    if args.cloud.strip().lower() not in ("auto", "all"):
        for cloud in clouds:
            if cloud not in found and not given.get(cloud):
                say(f"No {cloud} logs were given, so its permissions cannot be judged")
    return {c: found.get(c) or given.get(c) for c in clouds}


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = _parser().parse_args(argv)
    say = lambda m: print(m, file=sys.stderr)
    try:
        if args.logs_help:
            print(start.logs_help())
            return 0
        if args.check_receipt:
            where = args.folder[0] if args.folder else args.terraform or args.k8s or Path()
            lines, ok = receipt.check(args.check_receipt, pr.repo_root(where.resolve()), args.signers)
            print("\n".join(lines))
            return 0 if ok else 1
        if args.support:
            print(support.text())
            return 0
        if args.undo:
            back = start.undo(args.undo)
            say(f"Put back as before the last --apply: {', '.join(back)}")
            say("If the change was already live, run `terraform apply` or `kubectl apply` again.")
            return 0
        if args.setup:
            start.setup(say)
            if not (args.demo or args.folder):
                return 0
        if args.demo:
            opa.binary()  # say first what is missing, before anything is written
            args.folder = [start.demo(Path("trimguard-demo"))]
            argv = [str(args.folder[0]), *(a for a in argv if a not in ("--demo", "--setup"))]
            say(f"The example is in {args.folder[0]}. Look around and change it as you like.")
        if args.folder:
            _fill(args, say)
    except (RuntimeError, ValueError, OSError) as err:
        print(f"Stopped: {err}", file=sys.stderr)
        return 1
    args.argv = argv
    if not args.terraform and not args.k8s:
        print(start.WELCOME if not argv else "There is no Terraform code or Kubernetes YAML to check. Give a folder: "
              "trimguard FOLDER", file=sys.stderr)
        return 2
    if args.restore and not (args.cloudtrail or args.logs or args.k8s_audit):
        print("--restore needs the code and logs.", file=sys.stderr)
        return 2
    if args.guard and (args.restore or args.apply or args.open_pr or args.fix or args.quarantine):
        print("--guard only looks, so it does not go with options that change something.", file=sys.stderr)
        return 2
    if args.reject and not args.why:
        print("--reject needs --why, so that the next person knows the reason.", file=sys.stderr)
        return 2
    if (args.reject or args.approve) and (args.restore or args.guard):
        print("--reject and --approve belong to a normal run.", file=sys.stderr)
        return 2
    if args.fix and args.restore:
        print("--fix belongs to a normal run, not to --restore.", file=sys.stderr)
        return 2
    if args.advice and not args.advice_model:
        print("--advice needs --advice-model.", file=sys.stderr)
        return 2
    for name in ("restore", "terraform", "cloudtrail", "state", "trail", "last_accessed", "k8s", "k8s_audit",
                 "audit_policy", "config", "logs", "evidence", "var_file"):
        for path in [getattr(args, name)] if not isinstance(getattr(args, name), list) else getattr(args, name):
            if path and not path.exists():
                print(f"{path} does not exist.", file=sys.stderr)
                return 2
    for name, endings in (("terraform", ENDINGS), ("k8s", (".yaml", ".yml"))):
        folder = getattr(args, name)
        if folder and (why := _nothing_in(folder, endings, deep=name == "k8s")):
            print(f"--{name}: {why}", file=sys.stderr)
            return 2
    try:
        return _guard(args) if args.guard else _work(args)
    except (RuntimeError, ValueError, OSError) as err:
        print(f"Stopped: {err}", file=sys.stderr)
        return 1


def _fill(args, say):
    """Turn the folders given into options. An option that was given by hand wins."""
    if missing := [f for f in args.folder if not f.exists()]:
        raise ValueError(f"{missing[0]} does not exist")
    found = start.look(args.folder)
    if args.cloudtrail or args.k8s_audit or args.logs:
        found.pop("logs", None)
    for name in [n for n in found if getattr(args, n)]:
        found.pop(name)
    for name, value in found.items():
        setattr(args, name, value)
    if found:
        say(start.told(found))


def _nothing_in(folder: Path, endings: tuple, deep: bool) -> str:
    """Why there is nothing to check. Without this, a mistyped folder would look like a clean result."""
    if not folder.is_dir():
        return f"{folder} is a file. Give the folder it is in"
    if any(p.name.endswith(endings) for p in (folder.rglob("*") if deep else folder.iterdir())):
        return ""
    below = sorted({p.parent for e in endings for p in folder.rglob(f"*{e}") if ".terraform" not in p.parts})
    hint = f". Did you mean {below[0]}?" if below else ""
    return f"{folder} holds no {' or '.join(endings[:1] if not deep else endings)} files{hint}"


def _advice(args, data: dict, say) -> dict | None:
    """Ask for advice once everything is decided and written. A model that is down costs nothing but the advice."""
    stale = args.out / "advice.json"
    stale.unlink(missing_ok=True)
    if not args.advice:
        return None
    found = advice.ask(data, args.advice, args.advice_model, os.environ.get("TRIMGUARD_AI_KEY", ""))
    stale.write_text(json.dumps(found, indent=1), encoding="utf-8")
    if found["exam"] and not found["exam"]["passed"]:
        say("The model failed its exam, so its suggestions are left out: {right} of {picked} picks were right"
            .format(**found["exam"]))
        return found
    say(f"Advice for {len(found['items'])} changes"
        + (f", {found['dropped']} answers dropped because they broke the rules" if found["dropped"] else "")
        + (f", {found['failed']} questions failed ({found['first_error']})" if found["failed"] else ""))
    return found


def _inputs(args, clouds, files) -> Inputs:
    return Inputs(
        terraform=args.terraform, cloudtrail=files.get("aws"), manifests=args.k8s, k8s_audit=files.get("kubernetes"),
        gcp_logs=files.get("gcp"), azure_logs=files.get("azure"), clouds=clouds, evidence=args.evidence,
        gcp_project=args.project, var_files=args.var_file, workspaces=args.workspace,
        state=args.state, trail=args.trail, history=args.history, audit_policy=args.audit_policy,
        last_accessed=args.last_accessed, policy_dirs=args.policy_dir, account=args.account, region=args.region,
        workers=args.workers, settings=_settings(args), verified_only=args.verified_only,
        fix=[x.strip() for f in args.fix for x in f.split(",") if x.strip()], quarantine=args.quarantine,
        decide={k: start.numbers(",".join(v)) for k, v in (("rejected", args.reject), ("approved", args.approve)) if v},
        render=args.render, values=args.values, namespace=args.namespace, needs=_needs(args), aws_check=args.aws_check,
        why=args.why, by=args.by, until=args.until, only=start.numbers(",".join(args.only)), leave=start.numbers(",".join(args.skip)))


def _needs(args) -> dict:
    out = {}
    for item in args.needs:
        name, eq, file = item.partition("=")
        if not eq or not Path(file).is_file():
            raise ValueError(f"--needs {item}: write it as NAME=FILE, with a file that exists")
        out[name] = [*out.get(name, []), *others.needs(textfile.read(file))]
        if not out[name]:
            raise ValueError(f"{file} names no permission")
    return out


def _guard(args) -> int:
    """Look at a change to the code instead of at the logs."""
    say = lambda m: print(m, file=sys.stderr)
    clouds = _clouds(args)
    files = _route(args, clouds, say) if args.logs or args.cloudtrail else {}
    found = guard.run(_inputs(args, clouds, files), args.guard, args.folder, say)
    top = pr.repo_root(Path(args.terraform or args.k8s).resolve())
    args.out.mkdir(parents=True, exist_ok=True)
    text = guard.markdown(found, top)
    (args.out / "guard.md").write_text(text, encoding="utf-8")
    (args.out / "guard.json").write_text(json.dumps(found.data(top), indent=1), encoding="utf-8")
    print(guard.plain(found, top))
    say(f"For a pull request: {args.out / 'guard.md'}")
    return 3 if args.fail_on_findings and found.stops else 0


def _work(args) -> int:
    say = lambda m: print(m, file=sys.stderr)
    clouds = _clouds(args)
    files = _route(args, clouds, say)
    if not any(files.values()):
        say("No logs were given, so no permission can be judged. Only misconfigurations are checked. "
            "To get the logs: trimguard --logs-help")
    inputs = _inputs(args, clouds, files)
    result = restore.run(inputs, args.restore, say) if args.restore else run(inputs, say)
    tidy(result)
    base = pr.repo_root(result.root)
    if not all(Path(f).is_relative_to(base) for f in result.files):
        base = Path(os.path.commonpath([base, *result.files]))
    owners.fill(result, base)
    plan = None
    if args.terraform_plan and args.terraform:
        from .tfverify import check
        plan = check(result, base=base)
        say("Terraform plan agrees" if plan["ok"] else "Terraform plan disagrees: " + "; ".join(plan["problems"]))
    args.out.mkdir(parents=True, exist_ok=True)
    diff = pr.patch(result, base)
    (args.out / "changes.patch").write_bytes(diff.encode())  # as bytes, or Windows would change its line endings
    (args.out / "pull-request.md").write_text(pr.body(result, base), encoding="utf-8")
    data = report.data(result, base, diff, plan)
    (args.out / "report.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    (args.out / "timing.json").write_text(json.dumps(result.timing, indent=1), encoding="utf-8")
    given = {n: getattr(args, n) for n in ("state", "trail", "config", "audit_policy", "last_accessed")}
    slip = receipt.make(result, data, base, args.out, {
        "logs": [f for some in files.values() for f in (some if isinstance(some, list) else [some]) if f], "evidence": args.evidence,
        **{n: [f] for n, f in given.items() if f}}, __version__)
    (args.out / receipt.NAME).write_text(json.dumps(slip, indent=1), encoding="utf-8")
    (args.out / f"{receipt.NAME}.sig").unlink(missing_ok=True)
    if args.sign:
        receipt.sign(args.out, args.sign)
        say(f"Signed: {args.out / receipt.NAME}.sig")
    if args.restore:
        say(f"What to give back: {args.out / 'pull-request.md'}")
    else:
        # Only the page repeats the command, to build others from it. The rest stays the same however it was typed.
        page = report.html(data | {"command": start.command(args.argv)}, _advice(args, data, say))
        (args.out / "report.html").write_text(page, encoding="utf-8")
        (args.out / "report.sarif").write_text(json.dumps(report.sarif(data, __version__), indent=1), encoding="utf-8")
        if args.open:
            webbrowser.open((args.out / "report.html").resolve().as_uri())
    if plan and not plan["ok"]:
        say("Nothing was applied or pushed." + ("" if args.restore else f" See {args.out / 'report.html'}"))
        return 1
    if args.apply:
        if result.files:
            start.apply(result.files, args.out)
        say(f"Updated {len(result.files)} files" + (f". To take it back: {start.undo_command(args.out)}" if result.files else ""))
    if (old := start.stale(result.until)) and not args.demo:
        say(f"Note: the logs end {old} days ago. What was used since then is not in them. Fetch newer logs before you apply anything")
    if not args.restore:
        say(start.summary(data, args.argv, args.out, args.apply))
    if args.open_pr:
        if not result.files:
            say("Nothing to change, so no pull request was opened")
        else:
            token = os.environ.get("GITHUB_TOKEN")
            if not token:
                raise RuntimeError("set GITHUB_TOKEN to open a pull request")
            say("Pull request: " + pr.open_pull_request(result, args.open_pr, token, args.base))
    # A refused call that has to be given back by hand is a finding too, so a watch never misses it.
    found = result.files or (args.restore and result.skipped)
    return 3 if args.fail_on_findings and found else 0


if __name__ == "__main__":
    sys.exit(main())
