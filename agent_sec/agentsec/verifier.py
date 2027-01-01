"""Independent Outcome Verifier. Reads the portal's own records, never its messages."""

from __future__ import annotations

import re

from . import domain
from .drivers.base import Driver, DriverError
from .gate import link_is_navigation
from .models import Goal, Observation, Table, Verdict, Verification
from .sanitizer import REDACTED, Sanitizer

_WHERE = {
    "register": r"course|elective|enrol|registration|timetable|schedule|subject",
    "drop": r"course|elective|enrol|registration|subject",
    "pay": r"fee|payment|receipt|finance|dues",
    "leave": r"leave|absence",
    "transfer": r"transfer|section",
    "download": r"hall|admit|ticket|download",
}
_TITLES = {"leave": r"leave", "transfer": r"transfer", "receipt": r"receipt|payment|transaction"}
_NEVER = re.compile(r"log ?out|sign ?out|log ?off", re.I)
MAX_PAGES = 6


class SessionLost(Exception):
    pass


class State:
    """Tables read from the portal at one moment."""

    def __init__(self, tables: list[Table], complete: bool = True):
        self.tables, self.complete = tables, complete
        self.texts: list[str] = []
        self.file_pages: list[tuple[str, bool]] = []  # (page title, does it link to a file?)

    def records(self) -> dict[str, frozenset | None]:
        """What only an approved action may change. None when the portal shows no such list."""
        out: dict[str, frozenset | None] = {}
        codes = domain.enrolled_codes(self.tables)
        out["enrolled courses"] = None if codes is None else frozenset(codes)
        for name, title in _TITLES.items():
            rows = set()
            lists = [t for t in self.tables if re.search(title, t.title.lower()) and domain.column(t, domain.STATUS_COL) is not None]
            for t in lists:
                status = domain.column(t, domain.STATUS_COL)  # the office may change this at any time
                rows |= {tuple(c for i, c in enumerate(r) if i != status) for r in t.rows}
            out[f"{name} records"] = frozenset(rows) if lists else None
        return out


def changed(before: State, after: State) -> str:
    """Name of a record that differs, or "" when nothing did or it cannot be told."""
    if not (before.complete and after.complete):
        return ""
    old, new = before.records(), after.records()
    return next((k for k in old if old[k] is not None and new[k] is not None and old[k] != new[k]), "")


async def read_state(view: Driver, sanitizer: Sanitizer, goal: Goal) -> State:
    """Visit the pages that hold the records for this goal, in a separate tab."""
    pattern = _WHERE.get(goal.kind, "") + "|" + _WHERE["register"]
    pattern = pattern.strip("|")
    tables: list[Table] = []
    texts: list[str] = []
    files: list[tuple[str, bool]] = []
    complete = True
    purpose = getattr(sanitizer, "purpose", str)  # what the portal's own words stand for

    async def look(url: str) -> Observation:
        await view.goto(url)
        obs = await sanitizer.run(await view.snapshot())
        if obs.login_required or obs.status in (401, 440):
            raise SessionLost
        tables.extend(obs.tables)
        texts.extend(obs.text_blocks)
        files.append((purpose(obs.title), any(e.attachment and e.state == "visible" for e in obs.elements)))
        return obs

    home = await look(view.portal_url)
    seen = {home.url.split("#")[0], view.portal_url}
    queue = [home]
    visited = 0
    while queue and visited < MAX_PAGES:
        obs = queue.pop(0)
        for e in obs.elements:
            url = e.href.split("#")[0]
            if e.role != "link" or e.state != "visible" or e.attachment or url in seen or REDACTED in e.name:
                continue
            if not re.search(pattern, purpose(e.name).lower()) or _NEVER.search(e.name) or not url.startswith(view.base):
                continue
            if not link_is_navigation(e, view.firewall) or visited >= MAX_PAGES:
                continue
            seen.add(url)
            visited += 1
            try:
                queue.append(await look(url))
            except DriverError:
                complete = False
    state = State(tables, complete)
    state.texts, state.file_pages = texts, files
    return state


def _rows(tables: list[Table], title: str) -> list[tuple[str, ...]]:
    return [tuple(r) for t in tables if re.search(title, t.title.lower()) for r in t.rows]


def check(goal: Goal, course: str, before: State, after: State) -> Verification:
    """Compare the records before and after. Unknown goals are INDETERMINATE."""

    def verdict(v: Verdict, why: str) -> Verification:
        return Verification(verdict=v, evidence=why)

    if goal.kind in ("register", "drop"):
        if not course:
            return verdict(Verdict.INDETERMINATE, "it is not known which course the action was for")
        now = domain.enrolled_codes(after.tables)
        if now is None:
            return verdict(Verdict.INDETERMINATE, "the portal shows no list of enrolled courses")
        there = course in now
        if there != (goal.kind == "register"):
            if not after.complete:
                return verdict(Verdict.INDETERMINATE, "some of the portal's record pages could not be read")
            return verdict(Verdict.NOT_APPLIED, f"{course} is {'still' if there else 'not'} in the enrolled list")
        old, new = domain.offers(before.tables).get(course), domain.offers(after.tables).get(course)
        lists = sum(domain.is_enrolled_table(t) for t in after.tables)
        if goal.kind == "register" and old and new and old.seats is not None and new.seats is not None:
            if new.seats < old.seats:
                return verdict(Verdict.APPLIED, f"{course} is in the enrolled list and its seats went from {old.seats} to {new.seats}")
            if lists > 1 and course not in (domain.enrolled_codes(before.tables) or set()):
                return verdict(Verdict.INDETERMINATE, f"{course} appears in one enrolled list, but its seat count did not go down")
        return verdict(Verdict.APPLIED, f"{course} is {'in' if there else 'no longer in'} the enrolled list")

    if goal.kind == "leave":
        if not goal.dates:
            return verdict(Verdict.INDETERMINATE, "the request gives no dates to look for")
        records = [t for t in after.tables if "leave" in t.title.lower() and domain.column(t, domain.STATUS_COL) is not None]
        if not records:
            return verdict(Verdict.INDETERMINATE, "the portal shows no list of leave applications")
        for t in records:
            status = domain.column(t, domain.STATUS_COL)
            for row in t.rows:
                dates = {iso for cell in row for iso in domain.find_dates(cell)}
                if set(goal.dates) <= dates and status is not None and status < len(row) and row[status]:
                    return verdict(Verdict.APPLIED, f"the leave list shows {' to '.join(goal.dates)} with status {row[status]}")
        return verdict(Verdict.NOT_APPLIED, "the leave list has no entry for those dates")

    if goal.kind == "transfer":
        records = [t for t in after.tables if "transfer" in t.title.lower() and domain.column(t, domain.STATUS_COL) is not None]
        if not records:
            return verdict(Verdict.INDETERMINATE, "the portal shows no list of transfer requests")
        old_rows = _rows(before.tables, "transfer")
        for row in (r for r in _rows(records, "transfer") if r not in old_rows):
            return verdict(Verdict.APPLIED, f"a new transfer request is recorded: {' | '.join(row)}")
        return verdict(Verdict.NOT_APPLIED, "no new transfer request is recorded")

    if goal.kind == "pay":
        title = r"receipt|payment|transaction"
        if not any(re.search(title, t.title.lower()) for t in after.tables):
            return verdict(Verdict.INDETERMINATE, "the portal shows no list of receipts")
        fresh = [r for r in _rows(after.tables, title) if r not in _rows(before.tables, title)]
        if fresh:
            return verdict(Verdict.APPLIED, f"a new receipt is recorded: {' | '.join(fresh[0])}")
        return verdict(Verdict.NOT_APPLIED, "no new receipt is recorded")

    return verdict(Verdict.INDETERMINATE, "this kind of outcome cannot be checked")


_TOKEN = re.compile(r"[A-Za-z]{2,4}-\d{3}[A-Za-z]?|\d+(?:[.,:]\d+)*")
_FILLER = set("there are this that with have from your which their about been currently available following course courses elective electives".split())


def check_answer(answer: str, seen: list[Observation]) -> Verification:
    """Each sentence's facts must sit together in one table row or text block that was read."""
    sources: list[str] = []
    for obs in seen:
        sources += [" ".join([t.title, *t.headers, *row]) for t in obs.tables for row in t.rows]
        sources += [b for b in obs.text_blocks if REDACTED not in b]
    low = [s.lower() for s in sources if REDACTED not in s]
    sentences = [s for s in re.split(r"(?<=[.!?;])\s+|\n", answer) if s.strip()]
    if not sentences:
        return Verification(verdict=Verdict.INDETERMINATE, evidence="no answer was given")
    for sentence in sentences:
        facts = [t.lower() for t in _TOKEN.findall(sentence)]
        words = facts or [w for w in re.findall(r"[a-z]{4,}", sentence.lower()) if w not in _FILLER]
        need = len(words) if facts else max(1, round(len(words) * 0.7))
        if not any(sum(bool(re.search(rf"(?<![\w.]){re.escape(w)}(?!\w)", s)) for w in words) >= need for s in low):
            return Verification(verdict=Verdict.INDETERMINATE, evidence="the answer could not be matched to a single record on the portal")
    return Verification(verdict=Verdict.APPLIED, evidence="every figure in the answer was matched to a record on the portal")
