"""A receipt for a run: what exactly was judged, on what evidence, what was decided, and how to take it back.

It holds fingerprints of the code, the logs and the results, so that a reviewer can tell weeks later whether the approval
is still about the files at hand. A signature is made with the reviewer's own SSH key and `ssh-keygen`; this tool keeps no key.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

from . import support, textfile

NAME = "receipt.json"
SPACE = "trimguard"  # the namespace of the signature, so that it cannot be passed off as one for something else
RESULTS = ("report.json", "changes.patch", "pull-request.md")


def digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while piece := fh.read(1 << 20):
            h.update(piece)
    return h.hexdigest()


def _files(paths) -> list[Path]:
    out = []
    for p in map(Path, paths):
        out += sorted(x for x in p.rglob("*") if x.is_file()) if p.is_dir() else [p]
    return list(dict.fromkeys(out))


def _all(paths) -> dict:
    files = _files(paths)
    each = sorted((p.name, _file(p)) for p in files)
    return {"files": len(each), "sha256": digest(json.dumps(each).encode())}


def make(result, report: dict, base: Path, out: Path, given: dict, version: str) -> dict:
    """`given`: {name: [files or folders]} of everything beside the code that went in."""
    catalogue = Path(__file__).parent / "data"
    return {
        "receipt": 1, "kind": report["kind"], "tool": {"name": "TrimGuard", "version": version, "data": _all([catalogue])["sha256"]},
        "made_from": {"code": {_rel(f, base): _file(f) for f in sorted(result.sources)},
                      **{name: _all(paths) for name, paths in sorted(given.items()) if paths}},
        "settings": result.settings, "logs_end": report["until"], "coverage": report["coverage"],
        "changes": [_change(c) for c in report["changes"]],
        "code_after": {_rel(f, base): digest(textfile.dressed(f, text)) for f, text in sorted(result.files.items())},
        "terraform_plan": report["terraform_plan"],
        "results": {n: _file(out / n) for n in RESULTS},
        "covers": {cloud: support.rows(cloud) for cloud in report["support"]},
        "undo": ["trimguard --undo OUT, right after --apply", "git revert, after a merge",
                 "trimguard FOLDER --restore OUT, with new logs, for only what was refused since"]}


def _rel(f, base) -> str:
    return Path(f).relative_to(base).as_posix() if Path(f).is_relative_to(base) else Path(f).name


def _change(c: dict) -> dict:
    """Four separate answers instead of one score: an unknown in one of them cannot hide behind the others."""
    v = c["verdicts"]
    return {
        "number": c["number"], "title": c["title"], "cloud": c["cloud"], "at": f"{c['file']}:{c['line']}", "verdict": c["tier"],
        "decision": c["ruling"] or {"decision": "not chosen" if not c["chosen"] else "blocked" if c["blocked"] else "pending"},
        "who_to_ask": c["ask"], "who_is_affected": c["who"], "what_runs_as_it": c["scope"].get("runs", []),
        "evidence": {**{k: v for k, v in c["scope"].items() if k != "runs"}, "doubts": c["review"], "settled by": c["wait"]},
        "coverage": {"used": v.get("used", 0), "kept, the logs cannot show it": v.get("blind", 0),
                     "removed, the logs would show it": v.get("unused", 0), "removed, not fully proved": v.get("assumed", 0)},
        "proof": {"allows nothing new": bool(c["proof"].get("proved")), "not covered": c["unread"]} if c["proof"] else {},
        "work": {"replayed": c["replayed"], "refused": c["broken"], "test on the last part of the log": c["backtest"]},
        "why_not": c["blocked"]}


def sign(out: Path, key: Path):
    signature = out / f"{NAME}.sig"
    signature.unlink(missing_ok=True)
    _keygen("-Y", "sign", "-n", SPACE, "-f", str(key), str(out / NAME))


def _keygen(*args, feed: bytes | None = None) -> str:
    try:
        run = subprocess.run(["ssh-keygen", *args], input=feed, capture_output=True)
    except FileNotFoundError:
        raise RuntimeError("signing needs ssh-keygen, which comes with OpenSSH") from None
    said = (run.stdout + run.stderr).decode(errors="replace").strip()
    if run.returncode:
        raise ValueError(said.splitlines()[-1] if said else "ssh-keygen failed")
    return said


def check(out: Path, base: Path, signers: Path | None = None) -> tuple[list[str], bool]:
    """What still holds: (lines to print, whether everything does)."""
    try:
        raw = (out / NAME).read_bytes()
        r = json.loads(raw)
        results, before, after = r["results"], r["made_from"]["code"], r["code_after"]
    except (OSError, ValueError, KeyError, TypeError) as err:
        raise ValueError(f"{out} holds no receipt that can be read ({err!r})") from None
    lines, ok = [], True
    bad = [n for n, want in results.items() if not (out / n).exists() or _file(out / n) != want]
    ok &= not bad
    lines.append(f"Changed since the run: {', '.join(bad)}" if bad else
                 "The report, the patch and the description are as the run wrote them")
    now = {f: _file(base / f) if (base / f).is_file() else "" for f in before}
    odd = [f for f in before if now[f] not in (before[f], after.get(f, before[f]))]
    done = [f for f in after if now.get(f) == after[f] != before[f]]
    if odd:
        ok = False
        lines.append(f"The code is not what was judged: {', '.join(odd[:8])}{' and more' if len(odd) > 8 else ''}. Run TrimGuard again "
                     "before you rely on this")
    elif after and len(done) == len(after):
        lines.append("The code holds exactly the result of this run")
    elif done:
        ok = False
        lines.append(f"Only a part was written: {', '.join(done)}")
    else:
        lines.append("The code is exactly what was judged. Nothing of this run has been written into it")
    try:
        lines.append(_signed(out, raw, signers))
    except ValueError as err:
        ok = False
        lines.append(f"The signature is not good: {err}")
    waiting = [c for c in r["changes"] if c["decision"]["decision"] == "pending" and c["verdict"] == "review"]
    lines.append(f"{len(r['changes'])} changes, {len(waiting)} still waiting for somebody's judgement")
    return lines, ok


def _signed(out: Path, raw: bytes, signers: Path | None) -> str:
    signature = out / f"{NAME}.sig"
    if not signature.exists():
        if signers:
            raise ValueError("there is none")
        return "It is not signed"
    if signers is None:
        said = _keygen("-Y", "check-novalidate", "-n", SPACE, "-s", str(signature), feed=raw)
        return f"{said.splitlines()[0]}. Whose key that is was not checked; name the people you trust with --signers"
    who = _keygen("-Y", "find-principals", "-s", str(signature), "-f", str(signers)).splitlines()[0]
    _keygen("-Y", "verify", "-n", SPACE, "-I", who, "-f", str(signers), "-s", str(signature), feed=raw)
    return f"Signed by {who}"
