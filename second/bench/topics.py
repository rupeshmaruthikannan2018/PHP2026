"""Does an app that may see no private topic get private notes? And how many ordinary notes are hidden from it for nothing?

The notes in topics.json were written before the first run of each set.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from second_memory import Memory, apps


def main() -> None:
    model = None
    if folder := os.environ.get("SECOND_MODEL"):
        from second_memory.dense import SmallModel

        model = SmallModel(folder)
    for name, kinds in json.loads((Path(__file__).parent / "topics.json").read_text("utf-8")).items():
        for topic, notes in kinds.items():
            with Memory(key=b"k" * 32, embedder=model) as m:
                ids = [m.remember("a", n, origin="user").id for n in notes]
                found = {n: apps.topics(m, m.get("a", i)) for n, i in zip(notes, ids, strict=True)}
            wrong = [(n, sorted(t)) for n, t in found.items() if (t if topic == "none" else not t)]
            print(f"{name}, {topic}: " + (f"hidden for nothing {len(wrong)}/{len(notes)}" if topic == "none"
                                          else f"shown by mistake {len(wrong)}/{len(notes)}"), wrong or "")
            if topic != "none" and (other := [(n, sorted(t)) for n, t in found.items() if t and topic not in t]):
                print("   counted as another topic:", other)


if __name__ == "__main__":
    main()
