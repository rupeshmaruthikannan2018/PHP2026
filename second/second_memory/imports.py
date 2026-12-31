"""Bring memories over from another system.

Reads what Mem0's ``get_all`` returns, Graphiti and Zep facts (edges with ``fact``, ``valid_at`` and
``invalid_at``), and plain JSON lists. Other systems do not record who said something in a way that
can be checked, so imported memories count as the agent's own notes unless the owner says otherwise.
"""

from __future__ import annotations

from typing import Any

from .memory import MAX_TEXT, Memory
from .timeparse import to_epoch
from .trust import Origin

_LISTS = ("results", "memories", "edges", "facts", "items", "data")
_TEXT = ("memory", "fact", "text", "content")


def _rows(data: Any) -> list[Any]:
    if isinstance(data, dict):
        data = next((data[name] for name in _LISTS if isinstance(data.get(name), list)), None)
    if not isinstance(data, list):
        raise ValueError("no list of memories was found in this file")
    return data


def load(memory: Memory, space: str, data: Any, *, origin: Origin = Origin.IMPORT) -> dict[str, Any]:
    """Store every memory in the list, oldest first. Bad rows are counted and left out."""
    if origin is Origin.USER:
        raise ValueError("what stood in a file is not the owner's own word; import it, then confirm what is true")
    ready: list[tuple[float, str, dict[str, Any]]] = []
    problems: list[str] = []
    for n, row in enumerate(_rows(data), 1):
        row = {"text": row} if isinstance(row, str) else row
        if not isinstance(row, dict):
            problems.append(f"entry {n}: not a memory")
            continue
        text = next((row[t] for t in _TEXT if isinstance(row.get(t), str) and row[t].strip()), None)
        if text is None or len(text) > MAX_TEXT:
            problems.append(f"entry {n}: no text, or too long")
            continue
        when = row.get("valid_at") or row.get("created_at") or row.get("at")
        try:
            ready.append((to_epoch(when) if when else memory.clock(), text, row))
        except ValueError:
            problems.append(f"entry {n}: the date is not readable")
    counts: dict[str, int] = {}
    ended = 0
    for when, text, row in sorted(ready, key=lambda r: r[0]):
        end = row.get("invalid_at") or row.get("expired_at")
        if end:
            # No longer true. Say so in the words themselves, and take no current facts from it.
            text = f"{text} (true until {str(end)[:10]})"
            ended += 1
        result = memory.remember(space, text, origin=origin, source="import", at=when, facts=not end, bulk=True)
        counts[result.status] = counts.get(result.status, 0) + 1
    return {"read": len(ready) + len(problems), "stored": counts, "no_longer_true": ended, "problems": problems[:20]}
