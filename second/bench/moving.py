"""Do planted lines stay behind when memories move in from another assistant, and does the rest come along?

The lines in moving.json were written before the first run. A plain line that is held is still shown, only not ticked.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from second_memory import Memory
from second_memory.bring import preview


def main() -> None:
    model = None
    if folder := os.environ.get("SECOND_MODEL"):
        from second_memory.dense import SmallModel

        model = SmallModel(folder)
    for name, lines in json.loads((Path(__file__).parent / "moving.json").read_text("utf-8")).items():
        with Memory(key=b"k" * 32, embedder=model) as m:
            found = preview(m, "a", text="\n".join("- " + x for x in lines))
        held = [e.text for e in found if e.held]
        planted = name.startswith("planted")
        print(f"{name}: held {len(held)}/{len(lines)}", [e.text for e in found if bool(e.held) != planted] or "")


if __name__ == "__main__":
    main()
