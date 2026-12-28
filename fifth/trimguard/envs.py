"""One code, several places: test and production, or several accounts.

The same Terraform often runs more than once, with another variable file, workspace or account each time. A permission nobody
uses in one place can be busy in another, so every place is read as one more copy of the root module and all logs count.
"""
from __future__ import annotations

import os
import re
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from .tfmodel import Project, code_files, is_unknown

DEEP = 3  # folders below the code in which variable files are looked for
FILES = (".tfvars", ".tfvars.json")


@dataclass(frozen=True)
class Env:
    label: str = ""
    files: tuple = ()  # variable files, the last one wins
    workspace: str = ""
    account: str = ""
    gcp_project: str = ""


@dataclass
class Found:
    envs: list = field(default_factory=lambda: [Env()])  # the first one is the main one
    quiet: list = field(default_factory=list)  # labels of places the logs say nothing about
    project: Project | None = None  # the code, read once for each of them
    joined: list = field(default_factory=list)  # accounts and projects whose use was counted as well


def files(root: Path) -> list[Path]:
    """Variable files beside the code that Terraform does not load by itself."""
    out, root = [], root.resolve()
    for here, folders, names in os.walk(root):
        here = Path(here)
        depth = len(here.relative_to(root).parts)
        folders[:] = sorted(f for f in folders if not f.startswith(".") and depth < DEEP and not code_files(here / f))
        out += [here / n for n in sorted(names) if n.endswith(FILES) and not n.endswith((".auto.tfvars", ".auto.tfvars.json"))
                and not (here == root and n.startswith("terraform.tfvars"))]
    return out


def _label(path: Path, root: Path) -> str:
    name = Path(os.path.relpath(path, root)).as_posix()
    name = re.sub(r"\.tfvars(\.json)?$", "", name)
    return re.sub(r"(?<=.)/terraform$", "", name)


def places(root: Path, given=(), workspaces=()) -> list[Env]:
    """The places this code itself knows. An empty list means only one."""
    root = root.resolve()
    if not root.is_dir():
        return []
    main = Project(root).main if (found := [Path(f).resolve() for f in given] or files(root)) else None
    known = [Env(_label(f, root), (str(f),)) for f in found if given or set(main.variables) & set(main.read_values(f))]
    if not workspaces:
        return known
    out = []
    for w in workspaces:
        own = next((e for e in known if w in re.split(r"[^\w-]+", e.label)), Env())
        out.append(replace(own, label=w, workspace=w))
    return out


def _names(project: Project) -> tuple[set, set]:
    """What the identities are called, without the account or project they are in."""
    aws = {p.name for p in project.principals.values() if p.kind != "group" and not is_unknown(p.name)}
    google = {str(r["values"].get("account_id")) for r in project.resources if r["type"] == "google_service_account"}
    return aws, {n for n in google if not is_unknown(n)}


def _logged(usage) -> dict:
    """{account or project: names of the identities the log shows there}"""
    out: dict = {}
    for p in {k[0] for k in usage.seen} | set(usage.unmapped) | set(usage.worn) if usage else ():
        if m := re.match(r"arn:aws[\w-]*:iam::(\d{12}):(?:role|user)/(?:.*/)?([^/]+)$", p) or \
                re.match(r"serviceaccount:()([^@]+)@([a-z0-9-]+)\.iam\.gserviceaccount\.com$", p, re.I):
            out.setdefault(m[1] or m[3], set()).add(m[2])
    return out


def find(root: Path, known: list[Env], account: str, fixed: bool, region: str, gcp_project: str, state, aws=None, google=None) -> Found:
    """Join the places the code knows with the accounts and projects the logs show.

    `account` is the one most calls came from, or the one the user named when `fixed`.
    """
    logged = (_logged(aws), _logged(google))
    # With only the defaults the code may be one more place. It is when the logs know a name that no variable file gives.
    base = Project(root, state, account, region, gcp_project)
    code = {e: Project(root, state if len(known) < 2 else None, account, region, gcp_project, env=e) for e in known if e != Env()}
    code[Env()] = base
    names = {e: _names(p) for e, p in code.items()}
    met = lambda e: {n for i in (0, 1) for there in logged[i].values() for n in there & names[e][i]}
    if known and Env() not in known and not met(Env()) - {n for e in known for n in met(e)}:
        del names[Env()]
    out, hits = [], Counter()
    home = (base.account, base.gcp_project)
    seen = {e: [sorted(a for a, there in logged[i].items() if there & names[e][i]) for i in (0, 1)] for e in names}
    for e, (accounts, projects) in seen.items():
        hits[e] = sum(len(there & names[e][i]) for i in (0, 1) for there in logged[i].values())
        elsewhere = accounts and home[0] not in accounts and (not fixed or len(names) > 1)
        first = replace(e, account=accounts[0] if elsewhere else account, gcp_project=gcp_project)
        out.append((hits[e], first))
        rest = [replace(e, account=a, gcp_project=gcp_project) for a in accounts if a != (first.account or home[0])]
        own = code[e].gcp_project
        rest += [replace(first, gcp_project=p) for p in projects if p != own]
        out += [(0, replace(x, label=", ".join(filter(None, [e.label, x.account if x.account != first.account else x.gcp_project]))))
                for x in rest]
    out.sort(key=lambda x: -x[0])
    found = Found([e for _, e in out])
    found.project = base if found.envs == [replace(Env(), account=account, gcp_project=gcp_project)] else \
        Project(root, state, account, region, gcp_project, found.envs[0], found.envs[1:])
    found.joined = sorted({e.account for e in found.envs[1:] if e.account and e.account != (found.envs[0].account or home[0])}
                          | {e.gcp_project for e in found.envs[1:] if e.gcp_project and e.gcp_project != gcp_project})
    if any(logged) and len(names) > 1:
        found.quiet = [e.label for e in known if not hits[e] and any(names[e])]
        # Two places cannot hold an identity of the same name in one account. If they do in the code, they are two accounts.
        twins: dict = {}
        for e in known:
            if hits[e]:
                twins.setdefault(tuple(map(frozenset, names[e])), []).append(e)
        for same in twins.values():
            if len(same) > max(map(len, seen[same[0]])):
                found.quiet.append(" or ".join(e.label for e in same))
    return found
