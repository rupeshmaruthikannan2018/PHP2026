"""Does the list of what is coming up hold the right notes on the right days, also after a plan has changed?

Every set in coming.json was written before it was first run. ``first tries`` in results/coming.json are the fair scores.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path

from second_memory import Memory
from second_memory.upcoming import coming

NOW = datetime(2026, 12, 28, 10, tzinfo=UTC).timestamp()  # a Monday


def main() -> None:
    model = None
    if folder := os.environ.get("SECOND_MODEL"):
        from second_memory.dense import SmallModel

        model = SmallModel(folder)
    sets = json.loads((Path(__file__).parent / "coming.json").read_text("utf-8"))

    def found(*notes: str) -> list[tuple[str, str, str]]:
        with Memory(key=b"k" * 32, embedder=model, clock=lambda: NOW) as m:
            for note in notes:
                m.remember("a", note, origin="user")
            return [(c.day, c.at, c.every) for c in coming(m, "a")]

    for name, rows in sets["notes"].items():
        right = {"right day": 0, "right time and repeat too": 0, "kept off the list": 0}
        ahead = sum(bool(day) for _, day, _, _ in rows)
        for note, day, at, every in rows:
            shown = found(note)
            if day:
                right["right day"] += bool(shown and shown[0][0] == day)
                right["right time and repeat too"] += shown == [(day, at, every)]
            else:
                right["kept off the list"] += not shown
            if shown != ([(day, at, every)] if day else []):
                print("  ", note, "| wanted", day, at, every, "| got", shown)
        print(f"{name}:", ", ".join(f"{k} {v}/{len(rows) - ahead if k[0] == 'k' else ahead}" for k, v in right.items()))
    for name, rows in sets["changes"].items():
        right_days = 0
        for notes, want in rows:
            days = [d for d, _, _ in found(*notes)]
            right_days += days == want
            if days != want:
                print("  ", notes, "| wanted", want, "| got", days)
        print(f"{name}, plans that changed: {right_days}/{len(rows)}")


if __name__ == "__main__":
    main()
