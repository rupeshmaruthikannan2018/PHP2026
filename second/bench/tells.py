"""After a note is erased, is a text that says the same in other words, and was never linked to it, offered to the owner?"""

from __future__ import annotations

import json
import os
from pathlib import Path

from second_memory import Memory
from second_memory.dense import SmallModel

CASES = json.loads(Path(__file__).with_name("tells.json").read_text())


def run(part: str, model: SmallModel | None) -> dict[str, object]:
    offered, first, others, missed = 0, 0, 0, []
    for note, retold in CASES[part]:
        with Memory(key=b"k" * 32, embedder=model) as m:
            for text in CASES["others"]:
                m.remember("s", text, origin="user")
            told = m.remember("s", note, origin="user").id
            for _, text in CASES[part]:
                m.remember("s", text, origin="agent", kind="episode")
            seen = [t["sentence"] for t in m.forget("s", [told or ""]).may_still_tell]
            offered += retold in seen
            first += seen[:1] == [retold]
            others += len([s for s in seen if s != retold])
            if retold not in seen:
                missed.append(retold)
    n = len(CASES[part])
    return {"offered": f"{offered}/{n}", "offered first": f"{first}/{n}", "others offered for each": round(others / n, 1),
            "missed": missed}


if __name__ == "__main__":
    folder = os.environ.get("SECOND_MODEL", "off")
    models = {"word rules only": None, **({"with the small model": SmallModel(folder)} if folder != "off" else {})}
    print(json.dumps({f"{part}, {name}": run(part, model) for part in ("chosen on", "held out")
                      for name, model in models.items()}, indent=1))
