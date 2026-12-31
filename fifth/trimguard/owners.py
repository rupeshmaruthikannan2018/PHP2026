"""Who to ask about a change: a tag on the resource, the CODEOWNERS file, or whoever last touched those lines."""
from __future__ import annotations

import re
import subprocess
from collections import Counter
from functools import lru_cache
from pathlib import Path

from . import textfile

TAGS = ("owner", "team", "squad", "contact", "owned-by")
PLACES = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS", ".gitlab/CODEOWNERS")


def _pattern(rule: str) -> re.Pattern:
    """CODEOWNERS uses the rules of .gitignore, without its `!` and `[ ]`."""
    anchored = "/" in rule.rstrip("/")
    body = rule.strip("/")
    out, i = "", 0
    while i < len(body):
        if body.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif body.startswith("**", i):
            out, i = out + ".*", i + 2
        elif body[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif body[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(body[i]), i + 1
    # `docs/*` means the files right there, `docs/` and `docs` everything below.
    tail = "/.*" if rule.endswith("/") else "" if body.endswith("/*") else "(?:/.*)?"
    return re.compile(("" if anchored else "(?:.*/)?") + out + tail)


def rules(base: Path) -> list[tuple[re.Pattern, str]]:
    path = next((base / p for p in PLACES if (base / p).is_file()), None)
    out = []
    for line in textfile.read(path).splitlines() if path else ():
        words = line.split("#")[0].replace("\\ ", "\0").split()
        if words and not words[0].startswith(("[", "^[", "!")):
            out.append((_pattern(words[0].replace("\0", " ")), " ".join(words[1:])))
    return out


def by_file(found, file: str) -> str:
    """The last rule that fits wins, also when it names nobody."""
    return next((who for rx, who in reversed(found) if rx.fullmatch(file)), "")


def by_tag(tags) -> str:
    for name, value in tags.items() if isinstance(tags, dict) else ():
        if str(name).lower().rsplit("/", 1)[-1] in TAGS and isinstance(value, str) and value and "${" not in value:
            return value
    return ""


@lru_cache(None)
def _tracked(base: str) -> bool:
    try:
        run = subprocess.run(["git", "-C", base, "rev-parse", "--is-shallow-repository"], capture_output=True, text=True)
    except OSError:
        return False
    return run.stdout.strip() == "false"  # a shallow copy would name the wrong person


def by_history(base: Path, file: str, first: int, last: int) -> str:
    """The name, never the address, of whoever wrote most of these lines."""
    if not _tracked(str(base)):
        return ""
    run = subprocess.run(["git", "-C", str(base), "blame", "--line-porcelain", "-L", f"{first},{last}", "HEAD", "--", file],
                         capture_output=True, text=True, errors="replace")
    names = Counter(x[7:] for x in run.stdout.splitlines() if x.startswith("author "))
    return names.most_common(1)[0][0] if names else ""


def tag(changes, project, cluster):
    """Set `ask` from the tags of the identities, or of the role itself in Kubernetes."""
    accounts = {f"system:serviceaccount:{o.namespace}:{o.name}": o for o in cluster.of("ServiceAccount")} if cluster else {}
    for c in changes:
        some = [project.principals[p].tags for p in c.principals if project and p in project.principals]
        some += [t for o in [c.source if c.kind == "rbac" else None, *(accounts.get(p) for p in c.principals)] if o
                 for t in ((o.raw.get("metadata") or {}).get(k) or {} for k in ("labels", "annotations"))]
        if who := next((w for t in some if (w := by_tag(t))), ""):
            c.ask = f"{who} (tag)"


def fill(result, base: Path):
    """Set `ask` on every change that no tag settled."""
    found = rules(base)
    for c in result.changes:
        if c.ask or not c.file or not Path(c.file).is_relative_to(base):
            continue
        file, text = Path(c.file).relative_to(base).as_posix(), result.originals.get(c.file, "")
        line = lambda at, text=text: text.count("\n", 0, at) + 1
        spans = [(line(e.start), line(max(e.start, e.end - 1))) for e in c.edits if e.file == c.file]
        if who := by_file(found, file):
            c.ask = f"{who} (CODEOWNERS)"
        elif not found and text and spans:
            who = by_history(base, file, min(a for a, _ in spans), max(b for _, b in spans))
            c.ask = f"{who} (wrote most of these lines)" if who else ""
