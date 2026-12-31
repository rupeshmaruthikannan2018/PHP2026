"""Turn a result into a patch, a description, and a pull request."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import kin, net, textfile, waits
from .iam import rank

BRANCH = "trimguard/least-privilege"
CLOUD_NAMES = {"aws": "AWS", "gcp": "Google Cloud", "azure": "Azure", "kubernetes": "Kubernetes"}
TITLES = {"trim": "Remove cloud permissions nobody uses",
          "restore": "Give back permissions that turned out to be needed"}


def repo_root(path: Path) -> Path:
    run = subprocess.run(["git", "-C", str(path), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(run.stdout.strip()) if run.returncode == 0 else path


def patch(result, base: Path) -> str:
    out = []
    for f, new in sorted(result.files.items()):
        name = Path(f).relative_to(base).as_posix()
        out += textfile.diff(f, new, name)
    return "".join(out)


def _code(text) -> str:
    """Names come from other people's files, so they may not break out of the formatting."""
    return "`" + re.sub(r"[`\r\n]", "'", str(text)) + "`"


def _plain(text) -> str:
    return re.sub(r"([\\`*_\[\]<>|@#])", r"\\\1", str(text)).replace("\n", " ")


def _held(x) -> str:
    """One thing left alone, with the text to paste if there is one."""
    line = f"- {_code(x.title)}: {_plain(x.reason)}"
    return line if not x.text else f"{line}\n\n  ~~~\n" + "".join(f"  {t}\n" for t in x.text.replace("~~~", "").split("\n")) + "  ~~~"


def _short(names, limit=8) -> str:
    names = list(names)
    return ", ".join(map(_code, names[:limit])) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def restore_body(result, base: Path) -> str:
    if not result.accepted and not result.skipped:
        return "Nothing that an earlier clean-up removed has been refused since.\n"
    out = ["## Give back permissions that turned out to be needed", "",
           "These calls worked before the least-privilege change and were refused after it. Each one gets back only "
           "what it asked for.", "",
           "**Check first that you know the job.** A stolen key trying doors leaves the same trace.", ""]
    for c in result.accepted:
        out.append(f"- [ ] **{_plain(c.title)}** ({_plain(Path(c.file).relative_to(base).as_posix())})")
        for d in c.decisions:
            out.append(f"  - {_code(d.action)}, last refused {d.last[:16].replace('T', ' ')} UTC")
        out += [f"  - Now allowed again for {_code(', '.join(s.resources) or 'the same resources as before')}"
                for s in getattr(c, "added", ())]
        out.append(f"  - Asked for by {_short(p.split(':', 5)[-1] for p in c.principals)}")
        out += [f"  - Note: {_plain(n)}" for n in c.notes]
    out += ["", "Z3 proved that nothing here goes beyond what was allowed before the change, and Open Policy Agent "
                "confirmed that the refused calls would work again.", ""]
    if result.skipped:
        out += ["### To do by hand", ""] + list(map(_held, result.skipped)) + [""]
    return "\n".join(out)


def body(result, base: Path | None = None) -> str:
    base = base or repo_root(result.root)
    if result.kind == "restore":
        return restore_body(result, base)
    s, ready = result.stats, result.accepted
    sure = [c for c in ready if c.tier == "verified"]
    look = [c for c in ready if c.tier == "review"]
    out = ["## Remove cloud permissions nobody uses", ""]
    spans = [f"{v['events']:,} {CLOUD_NAMES[n]} calls over {v['days']:.0f} days" for n, v in s["clouds"].items()]
    span = " and ".join([", ".join(spans[:-1]), spans[-1]] if len(spans) > 1 else spans) or "the code alone"
    out.append(f"Based on {span}. {len(sure)} of these {len(ready)} changes passed every check; {len(look)} need "
               "your judgement first.")
    out += ["", "| | Before | After |", "|---|---|---|",
            *[f"| {CLOUD_NAMES[n]} permissions the changed policies grant | {v['granted_before']:,} | "
              f"{v['granted_after']:,} |\n| of which can change something | {v['write_before']:,} | "
              f"{v['write_after']:,} |" for n, v in s["clouds"].items() if v.get("granted_before")],
            f"| Routes to administrator | {s['admin_before']} | {s['admin_after']} |",
            f"| Routes to administrator or sensitive data | {s['paths_before']} | {s['paths_after']} |", ""]
    if look:
        n = waits.groups([waits.answer(c.review) for c in look])
        out += ["### Needs your judgement", ""]
        if n["give"] or n["until"]:
            out += [f"{n['ask']} need an answer from a person. {n['give'] + n['until']} may settle themselves with a file or newer logs, "
                    "so they can also wait for a later run.", ""]
        for c in look:
            out += _change(c, base, box=True)
        out.append("")
    if sure:
        out += ["### Passed every check", ""]
        for c in sure:
            out += _change(c, base)
        out.append("")
    out += ["### How each change was checked", "",
            "- **It grants nothing new.** An SMT solver (Z3) proved that no request is allowed now that was refused "
            "before, using the policy as read back from the edited file.",
            "- **Logged work still works.** Open Policy Agent replayed every request in the logs on both versions.",
            "- **It would have held up.** The same analysis on the first 80% of the log was tested on the rest.",
            "- **Blind spots are kept.** A permission the logs could not have shown is left in place and listed.", "",
            "This covers what the logs recorded. Work that runs less often than the log goes back can still need a "
            "removed permission.", "",
            "### If something breaks", "",
            "Get fresh logs and run the same command with `--restore` and the report folder: it gives back only the calls "
            "that were refused. To take everything back, revert this pull request and apply again.", ""]
    held = [x for x in result.skipped if x.kind != "nothing-to-do"]
    if held:
        out += ["<details><summary>Left alone</summary>", ""]
        out += list(map(_held, held[:60])) + ["", "</details>", ""]
    if result.notes:
        out += ["<details><summary>Not analysed</summary>", "", *(f"- {_plain(n)}" for n in dict.fromkeys(result.notes[:60])), "",
                "</details>", ""]
    text = "\n".join(out)
    return text if len(text) < 60000 else text[:59000] + "\n\n(shortened; the full list is in the report)\n"


def _change(c, base, box=False) -> list[str]:
    inside = Path(c.file).is_relative_to(base)
    where = f"{Path(c.file).relative_to(base).as_posix() if inside else Path(c.file).name}:{c.line}"
    out = [f"{'- [ ] ' if box else '- '}**{_plain(c.title)}** ({_plain(where)})"]
    if c.ask:
        out.append(f"  - Ask: {_plain(c.ask)}")
    if c.scope.get("runs"):
        out.append(f"  - Works as this identity: {_short(c.scope['runs'], 6)}")
    if c.kind in ("harden", "quarantine", "lift"):
        return [*out, *(f"  - {_plain(n)}" for n in c.notes), *(f"  - Check: {_plain(r)}" for r in c.review)]
    used = sorted({d.action for d in c.decisions if d.verdict == "used"})
    gone = sorted({d.action for d in c.decisions if d.verdict in ("unused", "assumed")}, key=rank)
    blind = sorted({d.action for d in c.decisions if d.verdict == "blind"}, key=rank)
    if used:
        out.append(f"  - Used: {_short(used)}")
    if gone:
        out.append(f"  - Removed: {_short(gone, 6)}")
    if c.kind != "restore" and (same := kin.kin(*kin.split(c.decisions))):
        out.append(f"  - Ask the owner about: {_short(same, kin.SHOWN)}. They were removed, but look like part of the "
                   "same job, so a rare run may need them")
    if blind:
        out.append(f"  - Kept because the logs cannot show them: {_short(blind, 6)}")
    out += [f"  - Check: {_plain(r)}" for r in c.review]
    if settled := waits.said(waits.answer(c.review)):
        out.append(f"  - {settled}")
    out += [f"  - Not checked: {_plain(r)}" for r in c.unread]
    out += [f"  - Note: {_plain(n)}" for n in c.notes]
    return out


def _git(cwd, *args) -> str:
    run = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if run.returncode:
        raise RuntimeError(f"git {' '.join(args)[:80]} failed: {run.stderr.strip()}")
    return run.stdout.strip()


def push_branch(result, base_branch: str, branch: str = BRANCH, remote: str = "origin") -> str:
    """Commit the changes on their own branch, in a separate worktree. The user's checkout is not touched."""
    root = repo_root(result.root)
    for f, old in result.originals.items():
        rel = Path(f).relative_to(root).as_posix()
        committed = subprocess.run(["git", "-C", str(root), "show", f"{remote}/{base_branch}:{rel}"],
                                   capture_output=True)
        if committed.returncode or committed.stdout.decode("utf-8-sig").replace("\r\n", "\n") != \
                old.replace("\r\n", "\n"):
            raise RuntimeError(f"{rel} differs from {remote}/{base_branch}. Run this on an up-to-date checkout")
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "tree"
        _git(root, "worktree", "add", "--quiet", "--detach", str(tree), f"{remote}/{base_branch}")
        try:
            for f, new in result.files.items():
                textfile.write(tree / Path(f).relative_to(root), new)
            _git(tree, "add", "-A")
            # A CI runner has no git identity of its own.
            known = subprocess.run(["git", "-C", str(tree), "config", "user.email"], capture_output=True).stdout.strip()
            who = [] if known else ["-c", "user.name=trimguard", "-c", "user.email=trimguard@localhost"]
            _git(tree, *who, "commit", "--quiet", "-m", TITLES[result.kind])
            commit = _git(tree, "rev-parse", "HEAD")
            # Only this tool writes to this branch, and only over what it last saw there.
            _git(tree, "fetch", "--quiet", remote, "+refs/heads/*:refs/remotes/" + remote + "/*")
            seen = subprocess.run(["git", "-C", str(tree), "rev-parse", "--verify", "--quiet",
                                   f"refs/remotes/{remote}/{branch}"], capture_output=True, text=True).stdout.strip()
            _git(tree, "push", "--quiet", f"--force-with-lease=refs/heads/{branch}:{seen}", remote,
                 f"{commit}:refs/heads/{branch}")
        finally:
            _git(root, "worktree", "remove", "--force", str(tree))
    return commit


def _api(method: str, path: str, token: str, data: dict | None = None):
    base = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    req = urllib.request.Request(base + path, method=method, data=json.dumps(data).encode() if data else None, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "User-Agent": "trimguard"})
    try:
        with net.urlopen(req, 60) as r:
            return json.load(r)
    except urllib.error.HTTPError as err:
        raise RuntimeError(f"GitHub answered {err.code}: {err.read().decode(errors='replace')[:300]}") from None


def open_pull_request(result, repo: str, token: str, base_branch: str, branch: str = BRANCH, draft=True) -> str:
    """Push the branch and open the pull request, or refresh the one that is already open."""
    branch = branch if result.kind == "trim" else branch.replace("least-privilege", "give-back")
    push_branch(result, base_branch, branch)
    owner = repo.split("/")[0]
    text = body(result)
    query = urllib.parse.urlencode({"head": f"{owner}:{branch}", "base": base_branch, "state": "open"})
    existing = _api("GET", f"/repos/{repo}/pulls?{query}", token)
    if existing:
        return _api("PATCH", f"/repos/{repo}/pulls/{existing[0]['number']}", token, {"body": text})["html_url"]
    return _api("POST", f"/repos/{repo}/pulls", token, {
        "title": TITLES[result.kind], "head": branch, "base": base_branch, "body": text,
        "draft": draft})["html_url"]
