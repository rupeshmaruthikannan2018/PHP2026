"""Ask Terraform itself what the edited code would do."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import textfile
from .iam import as_list, parse_policy
from .tfmodel import code_files

ALLOWED = {"aws_iam_policy", "aws_iam_role_policy", "aws_iam_user_policy", "aws_iam_group_policy", "aws_iam_role",
           "aws_iam_role_policy_attachment", "aws_iam_user_policy_attachment", "aws_iam_group_policy_attachment",
           "aws_s3_bucket_public_access_block", "azurerm_role_assignment", "azurerm_role_definition",
           "google_project_iam_custom_role", "google_organization_iam_custom_role"}
ROLES = {"azurerm_role_definition", "google_project_iam_custom_role", "google_organization_iam_custom_role"}


def _allowed(rtype: str) -> bool:
    return rtype in ALLOWED or bool(re.fullmatch(r"google_\w+_iam_(member|binding)", rtype))


def _role_names(after: dict) -> list:
    """What a planned role allows and subtracts, in the form `Change.pairs` has it."""
    if "role_id" in after and isinstance(after.get("permissions"), list) and \
            not any(isinstance(p, dict) for p in after["permissions"]):
        return [sorted(after["permissions"]), [], [], []]
    part = next(iter(after.get("permissions") or []), {})
    return [sorted(a.lower() for a in part.get(k) or []) for k in ("actions", "not_actions", "data_actions",
                                                                   "not_data_actions")]


def _proved_names(change) -> list:
    out = [sorted(a.lower() if change.cloud == "azure" else a for s in new if s.effect == effect for a in s.actions)
           for _, new in change.pairs for effect in ("Allow", "Deny")]
    return (out + [[]] * 4)[:4]


def _planned(r: dict) -> tuple:
    """What Terraform wants to do, to tell a change of ours from one that was waiting anyway."""
    c = r["change"]
    return c["actions"], c.get("after"), c.get("after_unknown")


def _drifted(before: dict, after: dict) -> set:
    return {k for k in set(before or {}) | set(after or {}) if (before or {}).get(k) != (after or {}).get(k)}


def binary(folder: Path | None = None) -> str:
    """Only OpenTofu reads .tofu files, so code that has them is never checked with Terraform."""
    opentofu = folder is not None and any(".tofu" in f.name for f in code_files(folder))
    found = os.environ.get("TRIMGUARD_TERRAFORM") or not opentofu and shutil.which("terraform") or shutil.which("tofu")
    if not found:
        raise RuntimeError(f"{'tofu' if opentofu else 'terraform'} was not found. Install it, or set TRIMGUARD_TERRAFORM")
    return found


def check(result, base: Path | None = None) -> dict:
    """Ask Terraform about every place the code runs in that has settings of its own."""
    done, answers = set(), []
    for e in result.envs or (None,):
        settings = (e.files, e.workspace) if e else ()
        if settings not in done:
            done.add(settings)
            answers.append((e, _one(result, base, e, f"({e.label})." if answers else "")))
    if len(answers) == 1:
        return answers[0][1]
    return {"ok": all(a["ok"] for _, a in answers), "problems": [f"{e.label}: {p}" for e, a in answers for p in a["problems"]],
            "changes": [x for _, a in answers for x in a["changes"]]}


def _one(result, base: Path | None, env, prefix: str) -> dict:
    """Plan the original and the edited code in scratch copies and compare.

    Anything planned for the edited code that was not already planned must be a policy change,
    and every planned policy must be exactly the one that was proved safe.
    """
    top, terraform = base or result.root, binary(result.root)
    problems, seen = [], []
    with tempfile.TemporaryDirectory() as tmp:
        plans = []
        for name in ("before", "after"):
            copy = Path(tmp) / name
            shutil.copytree(top, copy, ignore=shutil.ignore_patterns(".git"), symlinks=True)
            if name == "after":
                for f, text in result.files.items():
                    textfile.write(copy / Path(f).relative_to(top), text)
            plans.append(_plan(copy / result.root.relative_to(top), terraform, env))
        already = {r["address"]: _planned(r) for r in plans[0].get("resource_changes", [])
                   if r["change"]["actions"] not in (["no-op"], ["read"])}
        def own(addresses):  # Terraform plans one place at a time and does not know what this tool calls it
            return {a: a.removeprefix(prefix) for a in addresses if a.startswith(prefix or "(") == bool(prefix)}
        here = lambda c: own(c.source.owners).values()
        proved, roles = {}, [_proved_names(c) for c in result.accepted if c.kind in ("grant", "role")]
        repaired = {a: c.source.keys for c in result.accepted if getattr(c.source, "kind", "") in ("repair", "quarantine")
                    for a in here(c)}
        first = {r["address"]: r["change"].get("after") or {} for r in plans[0].get("resource_changes", [])}
        owned = {a for c in result.accepted if c.kind in ("grant", "delete-grant") or c.kind == "quarantine" and c.source.keys
                 for a in here(c)}
        for c in result.accepted:
            if c.kind in ("edit", "delete", "restore"):
                for addr in here(c):
                    proved[addr] = c.pairs
            elif c.kind == "replace-managed":
                for a in own(x.address for x in c.twins).values():
                    proved[a.replace("_policy_attachment.", "_policy.")] = c.pairs
            elif c.kind == "quarantine":
                proved.update({b: c.source.adds[a] for a, b in own(c.source.adds).items()})
        for r in plans[1].get("resource_changes", []):
            acts = r["change"]["actions"]
            if acts in (["no-op"], ["read"]) or already.get(r["address"]) == _planned(r):
                continue
            seen.append({"address": r["address"], "actions": acts})
            if r["address"] in repaired:
                if "delete" in acts:
                    problems.append(f"{r['address']} would be deleted and made again")
                elif more := _drifted(first.get(r["address"]), r["change"].get("after")) - repaired[r["address"]]:
                    problems.append(f"{r['address']} would also change in {', '.join(sorted(more))}")
                continue
            if not _allowed(r["type"]):
                problems.append(f"{r['address']} would also change")
            elif r["type"] == "aws_iam_role" and _drifted(r["change"]["before"], r["change"]["after"]) \
                    - {"inline_policy", "managed_policy_arns"}:
                problems.append(f"{r['address']} would change in more than its policies")
            if r["type"] in ROLES and r["change"].get("after"):
                if _role_names(r["change"]["after"]) not in roles:
                    problems.append(f"{r['address']}: Terraform plans a different role than the one that was proved")
            elif r["type"] not in ALLOWED - {"azurerm_role_assignment"} and r["address"] not in owned:
                problems.append(f"{r['address']} would also change")
            planned = (r["change"].get("after") or {}).get("policy")
            if planned and r["type"] != "aws_s3_bucket_public_access_block":
                now = _norm(parse_policy(planned))
                if not any(now == _norm(new) for _, new in proved.get(r["address"], [])):
                    problems.append(f"{r['address']}: Terraform plans a different policy than the one that was proved")
        missing = [a for a in proved if a not in {s["address"] for s in seen} and proved[a] and proved[a][0][1]
                   and "inline_policy" not in a]
        missing += sorted(owned - {s["address"] for s in seen})
        problems += [f"{a}: Terraform plans no change for it" for a in missing]
    return {"ok": not problems, "problems": problems, "changes": seen}


def _norm(statements):
    return sorted((s.effect, sorted(a.lower() for a in s.actions), sorted(as_list(s.not_actions)), sorted(s.resources),
                   sorted(s.not_resources), s.condition) for s in statements)


def _plan(folder: Path, terraform: str, place=None) -> dict:
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "TF_INPUT": "0"}
    if place and place.workspace:  # chosen for these commands only: `workspace new` could make a real one in a shared backend
        env["TF_WORKSPACE"] = place.workspace

    def tf(*args):
        run = subprocess.run([terraform, f"-chdir={folder}", *args], capture_output=True, text=True, env=env,
                             timeout=900)
        if run.returncode:
            raise RuntimeError(f"terraform {args[0]} failed: {(run.stderr or run.stdout).strip()[-1200:]}")
        return run.stdout
    if not (folder / ".terraform").exists():
        tf("init", "-no-color")
    files = [f"-var-file={f}" for f in place.files] if place else []
    tf("plan", "-no-color", "-lock=false", "-out=trimguard.tfplan", *files)
    return json.loads(tf("show", "-json", "trimguard.tfplan"))


def tidy(result):
    """Run `terraform fmt` on edited files that followed its style before. Skipped without Terraform."""
    try:
        tool = binary()
    except RuntimeError:
        return

    def fmt(text):
        run = subprocess.run([tool, "fmt", "-"], input=text, capture_output=True, text=True)
        return run.stdout if run.returncode == 0 else None
    for f, new in result.files.items():
        if f.endswith((".tf", ".tofu")) and fmt(result.originals[f]) == result.originals[f]:
            result.files[f] = fmt(new) or new
