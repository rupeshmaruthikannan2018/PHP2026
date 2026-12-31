"""How old is a permission? One that was added last week had no time to show up in the logs, so silence says little about it.

The history of the code in git tells. Without it, CloudTrail still shows when a role was made.
"""
from __future__ import annotations

import subprocess
from datetime import timedelta
from pathlib import Path

from . import engine, graph, guard, k8s, waits
from .events import Usage, _time
from .iam import expand
from .refine import ASSUMED, UNUSED
from .tfmodel import code_files, plain


def _git(where: Path, *args) -> str:
    try:
        run = subprocess.run(["git", "-C", str(where), *args], capture_output=True, text=True, errors="replace")
    except OSError:
        return ""  # git is not installed
    return run.stdout.strip() if run.returncode == 0 else ""


def _allowed(inputs, cloud: str, project, cluster) -> dict:
    """{identity, and for Terraform also its address: permissions}"""
    out: dict = {}
    if cloud == "kubernetes":
        return {o.title: o.raw.get("rules") or [] for o in cluster.of("Role", "ClusterRole")}
    if cloud == "aws":
        for arn, statements in graph.View(project, None).statements.items():
            names = {a for s in statements if s.effect == "Allow" for a in expand(s)}
            out[arn] = out[plain(project.principals[arn].address)] = names
        return out
    model = engine.model_of(cloud, project, Usage())
    for g, statements, _ in model.view():
        for p in g.principals:
            out[p] = out.get(p, frozenset()) | model.expand(statements)
    return out


def doubt(inputs, project, cluster, changes, idle, ends: dict, born: dict) -> list[str]:
    """Send changes to a person when they remove something younger than the time the logs should cover. Returns notes."""
    notes, days = [], inputs.settings.min_days
    for cloud, end in ends.items():
        mine = [c for c in changes if c.cloud == cloud and c.decisions]
        lazy = [d for d in idle if d["cloud"] == cloud and not d["hold"]]
        if not end or not (mine or lazy) or days <= 0:
            continue
        limit = (_time(end) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        late = f"less than {days:.0f} days before the logs end, so there was little time to show use"
        fresh = {p for p, when in born.items() if when > limit} if cloud == "aws" else set()
        for d in lazy:
            if d["who"] in fresh:
                d["hold"] = f"it was made on {born[d['who']][:10]}, {late}"
        for c in mine:
            if new := sorted(set(c.principals) & fresh):
                c.review.append(waits.later(f"{', '.join(p.rsplit('/', 1)[-1] for p in new[:5])} was made on {born[new[0]][:10]}, "
                                            f"{late}", waits.after(max(born[p] for p in new), days)))
        source = cluster if cloud == "kubernetes" else project
        here = source.root if source.root.is_dir() else source.root.parent
        if _git(here, "rev-parse", "--is-shallow-repository") == "true":
            notes.append("The copy of the repository has no full history, so it is not known how old a permission is. Fetch all of it "
                         "(fetch-depth: 0)")
            continue
        commit = _git(here, "rev-list", "-1", f"--before={limit}", "HEAD", "--", ".")
        if not commit:
            continue  # not in git, or the repository is younger than the logs and says nothing
        key = "manifests" if cloud == "kubernetes" else "terraform"
        try:
            with guard.older(commit, {key: here}, [], engine.common_root(here, source.texts)) as was:
                if key == "terraform" and not code_files(was[key]):
                    continue  # it was in another folder then
                old = guard.read(inputs, was.get("terraform"), was.get("manifests"), project.account if project else "", light=True)
                before = _allowed(inputs, cloud, old.project, old.cluster)
        except (ValueError, OSError):
            notes.append(f"The code as it was {days:.0f} days before the logs end could not be read, so it is not known how old a "
                         "permission is")
            continue
        for d in lazy:
            if not d["hold"] and before and d["who"] not in before and plain(d["address"]) not in before:
                d["hold"] = f"it was added to the code {late}"
        for c in mine:
            gone = {d.action for d in c.decisions if d.verdict in (UNUSED, ASSUMED)}
            if cloud == "kubernetes":
                had = before.get(c.title, before.get(c.source.title if c.source else ""))
                new = sorted(gone & k8s.newer(had or [], c.before)) if had is not None or c.source.kind in ("Role", "ClusterRole") else []
            else:
                had = _had(c, project, before)
                new = sorted(gone - had) if had is not None else []
            if new:
                what = "All of this" if not had else ", ".join(new[:5]) + (f" and {len(new) - 5} more" if len(new) > 5 else "")
                c.review.append(waits.later(f"{what} {'was' if len(new) == 1 or not had else 'were'} added to the code {late}",
                                            waits.after(end, days)))
    return list(dict.fromkeys(notes))


def _had(c, project, before: dict):
    """What everybody this change is about could do then. None when nothing can be said."""
    found = []
    for p in c.principals:
        address = plain(project.principals[p].address) if project and p in project.principals else ""
        held = before.get(p, before.get(address))
        if held is None and not address:
            return None  # an identity from elsewhere, which this code never made
        found.append(set(held or ()))
    return set.intersection(*found) if found else None
