"""What each verdict covers and what it does not. One list for the screen, the report and the README."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import yaml

HOW = {"proved": "covered by the proof", "read": "read and counted", "kept": "left as it is and named",
       "person": "needs your judgement", "absent": "not looked at"}
TITLES = {"aws": "AWS", "gcp": "Google Cloud", "azure": "Azure", "kubernetes": "Kubernetes"}


@lru_cache(None)
def matrix() -> dict:
    return yaml.safe_load((Path(__file__).parent / "data" / "support.yaml").read_text(encoding="utf-8"))


def rows(cloud: str) -> list[dict]:
    return [{"what": r["what"], "how": HOW[r["how"]], "note": r.get("note", "")} for r in matrix()[cloud]]


def text() -> str:
    out = ["What stands behind \"passed every check\", and what this tool does not look at"]
    for cloud, title in TITLES.items():
        out += ["", title]
        for r in rows(cloud):
            out.append(f"  {r['how']:<25} {r['what']}" + (f"\n{'':28}{r['note']}" if r["note"] else ""))
    return "\n".join(out)
