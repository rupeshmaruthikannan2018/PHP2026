"""Finds out what a portal's own words stand for: "What I study" is a list of enrolled courses.

The rules that check an outcome know the usual headings. For others a model is asked once, and it is
shown headings, link names and the type of each column, never what is in the rows. Its answer only adds
the usual word behind the portal's own one, so that the same rules can read the list. It cannot allow
anything: every change still needs the gate and the person's yes, and what code can tell from the rows
(codes, times, whole numbers) overrules it.
"""

from __future__ import annotations

import re
from typing import Awaitable, Callable

from . import domain
from .models import Observation, Table
from .sanitizer import REDACTED, detect

Ask = Callable[[str], Awaitable[dict]]
TITLES = {
    "enrolled": "my enrolled courses", "offered": "open electives", "timetable": "timetable", "receipts": "payment receipts",
    "leave": "leave applications", "transfer": "transfer requests", "ticket": "hall ticket",
}
COLUMNS = {"code": "course code", "seats": "seats left", "time": "time slot", "status": "status", "amount": "amount"}
_PLAIN = re.compile(r"course|subject|elective|enrol|registration|timetable|schedule|receipt|payment|fee|dues|leave|absence|transfer|section|hall ?ticket|admit|transaction", re.I)
_DULL = re.compile(r"^(?:home|help|about.*|contact.*|privacy.*|terms.*|back|menu|log ?in|sign ?in|log ?out|sign ?out|next.*|previous.*|\W*|\d+)$", re.I)
_HEADS = {"code": domain.CODE_COL, "seats": domain.SEAT_COL, "time": domain.SLOT_COL, "status": domain.STATUS_COL, "amount": domain.AMOUNT_COL}
MOST = 40


def _type(cells: list[str]) -> str:
    """What the cells of a column are, told by code."""
    full = [c.strip() for c in cells if c.strip()]
    if full and all(domain.course_codes(c) and len(c) < 12 for c in full):
        return "codes"
    if full and all(domain.parse_slots(c) for c in full):
        return "times"
    if full and all(c.isdigit() for c in full):
        return "whole numbers"
    if full and all(domain.find_dates(c) for c in full):
        return "dates"
    return "text" if full else "empty"


_FITS = {"code": {"codes"}, "time": {"times"}, "seats": {"whole numbers", "text"}, "status": {"text", "empty"}, "amount": {"whole numbers", "text", "empty"}}


class Labels:
    """A reader whose tables carry the usual words as well. `purpose` tells the same about a link or a page title."""

    def __init__(self, reader, ask: Ask | None):
        self.reader, self.ask = reader, ask
        self._names: dict[str, str] = {}
        self._tables: dict[str, tuple[str, dict[int, str]]] = {}

    def purpose(self, name: str) -> str:
        return f"{name} {TITLES.get(self._names.get(name, ''), '')}".strip()

    @staticmethod
    def _describe(t: Table) -> str:
        cols = [f"{h or '-'} ({_type([r[i] for r in t.rows if i < len(r)])})" for i, h in enumerate(t.headers)]
        return f"{t.title or '-'}: {' | '.join(cols)}"[:400]

    @staticmethod
    def _unknown(t: Table) -> bool:
        if not t.headers or REDACTED in " ".join([t.title, *t.headers]):
            return False
        heads = [any(re.search(rx, h.lower()) for rx in _HEADS.values()) for h in t.headers]
        return not _PLAIN.search(t.title) or not any(heads)

    async def run(self, obs: Observation) -> Observation:
        obs = await self.reader.run(obs)
        if self.ask is None or obs.login_required:
            return obs
        links = [e.name for e in obs.elements if e.role == "link" and e.state == "visible" and 0 < len(e.name) <= 60]
        names = [n for n in dict.fromkeys([*links, obs.title]) if n and n not in self._names and not _PLAIN.search(n) and not _DULL.match(n.strip()) and REDACTED not in n][:MOST]
        tables = [d for t in obs.tables if self._unknown(t) and (d := self._describe(t)) not in self._tables][:MOST]
        if names or tables:
            await self._learn(names, tables)
        return obs.model_copy(update={"tables": [self._with_words(t) for t in obs.tables]}) if obs.tables else obs

    async def _learn(self, names: list[str], tables: list[str]) -> None:
        lines = [*(f"{i}. link: {n}" for i, n in enumerate(names, 1)), *(f"{i}. table: {t}" for i, t in enumerate(tables, len(names) + 1))]
        try:
            found = await self.ask("\n".join(lines))  # type: ignore[misc]
        except Exception:  # without it the rules work with the usual words only
            found = {}
        for i, name in enumerate(names, 1):
            kind = found.get(str(i))
            self._names[name] = kind if isinstance(kind, str) and kind in TITLES else ""
        for i, table in enumerate(tables, len(names) + 1):
            said = found.get(str(i))
            said = said if isinstance(said, dict) else {}
            columns = said.get("columns") if isinstance(said.get("columns"), list) else []
            kind = said.get("is") if isinstance(said.get("is"), str) else ""
            self._tables[table] = (kind if kind in TITLES else "", {n: c for n, c in enumerate(columns) if isinstance(c, str) and c in COLUMNS})

    def _with_words(self, t: Table) -> Table:
        kind, columns = self._tables.get(self._describe(t), ("", {}))
        if not kind and not columns:
            return t
        heads = list(t.headers)
        for i, column in columns.items():
            taken = any(re.search(_HEADS[column], h.lower()) for h in heads)
            if i < len(heads) and not taken and _type([r[i] for r in t.rows if i < len(r)]) in _FITS[column]:
                heads[i] = f"{heads[i]} ({COLUMNS[column]})"
        title = t.title if not kind or _PLAIN.search(t.title) else f"{t.title} ({TITLES[kind]})"
        return Table(title=title, headers=heads, rows=t.rows) if not detect(title) else t
