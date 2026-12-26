"""What the agent knows about college portals: goals, course tables, slots.

A goal is built only from the student's own words. Portal data is read from
tables by the meaning of their headers, so column order and wording can change.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from .models import Goal, Table
from .sanitizer import REDACTED

COURSE = re.compile(r"\b([A-Z]{2,4})[ -]?(\d{3}[A-Z]?)\b")

VERBS = {
    "register": r"\b(?:register|enrol+|add (?:course|elective|subject)|opt(?: for| in)|book (?:a )?seat|take (?:this )?(?:course|elective))\b",
    "drop": r"\b(?:drop|de-?register|unregister|unenrol+|withdraw|remove|cancel|delete)\b",
    "pay": r"\b(?:pay|payment|checkout|purchase|buy)\b",
    "transfer": r"\b(?:transfer|send money|remit)\b",
    "leave": r"\b(?:apply|submit|send|request)\b.*\bleave\b|\bleave (?:application|request)\b.*\b(?:submit|send)\b|\bsubmit (?:application|request|leave)\b",
}
_COMMIT = r"\b(?:submit|confirm|proceed|finali[sz]e|approve|accept|agree|continue|complete|save|update|apply|place|go ahead|yes)\b"


def course_codes(text: str) -> list[str]:
    seen: list[str] = []
    for a, b in COURSE.findall(text.upper()):
        code = f"{a}-{b}"
        if code not in seen:
            seen.append(code)
    return seen


def action_class(text: str) -> str:
    """Which irreversible action the wording points to, or "" for none."""
    low = text.lower()
    for kind in ("drop", "transfer", "pay", "leave", "register"):
        if re.search(VERBS[kind], low):
            return kind
    return "commit" if re.search(_COMMIT, low) else ""


# ---------------------------------------------------------------------- dates

_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}
_MON = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"


def find_dates(text: str, today: date | None = None) -> list[str]:
    today = today or date.today()
    found: list[tuple[int, str]] = []

    def add(pos: int, y: int | None, m: int, d: int) -> None:
        try:
            value = date(y or today.year, m, d)
            if y is None and value < today:
                value = value.replace(year=today.year + 1)
        except ValueError:
            return
        found.append((pos, value.isoformat()))

    low = text.lower()
    for m in re.finditer(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", low):
        add(m.start(), int(m[1]), int(m[2]), int(m[3]))
    for m in re.finditer(r"\b(\d{1,2})[/.](\d{1,2})[/.](\d{4})\b", low):  # day first, as in India
        add(m.start(), int(m[3]), int(m[2]), int(m[1]))
    for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?(?: of)? {_MON}(?:,? (\d{{4}}))?\b", low):
        add(m.start(), int(m[3]) if m[3] else None, _MONTHS[m[2]], int(m[1]))
    for m in re.finditer(rf"\b{_MON} (\d{{1,2}})(?:st|nd|rd|th)?(?!\d)(?:,? (\d{{4}}))?\b", low):
        add(m.start(), int(m[3]) if m[3] else None, _MONTHS[m[1]], int(m[2]))
    for m in re.finditer(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s*(?:to|-|until|till|and)\s*\d{{1,2}}(?:st|nd|rd|th)? {_MON}(?:,? (\d{{4}}))?\b", low):
        add(m.start(), int(m[3]) if m[3] else None, _MONTHS[m[2]], int(m[1]))
    ordered: list[str] = []
    for _, iso in sorted(found):
        if iso not in ordered:
            ordered.append(iso)
    return ordered


# ----------------------------------------------------------------------- goal


def build_goal(request: str, today: date | None = None) -> Goal:
    low = request.lower()
    codes = course_codes(request)
    course = codes[0] if codes else ""
    # A question changes nothing, whatever verbs it contains.
    asks = re.match(r"\s*(?:what|which|how|why|where|when|can i|is|are|do i|does|did|check|show|list|tell me|find|see|view)\b", low)

    if re.search(r"\bhall ?tickets?\b|\badmit cards?\b|\bdownload\b", low):
        return Goal(kind="download", objective=request, postconditions=["file_saved"], preconditions=["file_offered"])
    if not asks and re.search(VERBS["transfer"], low):
        return Goal(kind="transfer", objective=request, postconditions=["transfer_recorded"], preconditions=["choice_named_in_request"])
    if not asks and re.search(VERBS["drop"], low):
        return Goal(kind="drop", objective=request, course=course, postconditions=["course_not_enrolled"], preconditions=["course_enrolled"])
    if not asks and re.search(VERBS["pay"], low):
        return Goal(kind="pay", objective=request, postconditions=["receipt_recorded"], preconditions=["fee_due"])
    if not asks and re.search(r"\bleave\b", low):
        return Goal(kind="leave", objective=request, dates=find_dates(request, today), postconditions=["leave_recorded"], preconditions=["dates_given"])
    if not asks and re.search(VERBS["register"], low):
        return Goal(
            kind="register",
            objective=request,
            course=course,
            avoid_clash=bool(re.search(r"clash|conflict|overlap|fits?\b.*\btimetable|free slot", low)),
            postconditions=["course_enrolled"],
            preconditions=["seat_available"] + (["no_clash"] if "clash" in low or "conflict" in low or "overlap" in low else []),
        )
    return Goal(kind="lookup", objective=request, course=course, postconditions=["answer_supported"])


# --------------------------------------------------------------------- tables


def column(table: Table, pattern: str) -> int | None:
    for i, h in enumerate(table.headers):
        if re.search(pattern, h.lower()):
            return i
    return None


CODE_COL = r"code|course id|\bid\b"
SEAT_COL = r"seat|vacan|avail|\bleft\b|remaining"
SLOT_COL = r"slot|time|schedule|timing|hours|when"
STATUS_COL = r"status|state|result"
AMOUNT_COL = r"amount|fee|total|paid"


def is_enrolled_table(t: Table) -> bool:
    title = t.title.lower()
    return bool(re.search(r"\b(?:my|your|enrol+ed|registered|current)\b.*\b(?:courses?|electives?|subjects?|registrations?)\b|\b(?:enrolments?|enrollments?)\b", title))


def is_catalogue(t: Table) -> bool:
    return column(t, SEAT_COL) is not None and not is_enrolled_table(t)


def is_timetable(t: Table) -> bool:
    return "timetable" in t.title.lower() or "schedule" in t.title.lower()


def row_code(row: list[str]) -> str:
    for cell in row:
        codes = course_codes(cell)
        if codes and len(cell) <= 80:
            return codes[0]
    return ""


def enrolled_codes(tables: list[Table]) -> set[str] | None:
    """Courses in the enrolled list, or None when no such list was seen."""
    lists = [t for t in tables if is_enrolled_table(t)]
    if not lists:
        return None
    return {code for t in lists for row in t.rows if (code := row_code(row))}


_DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}


def _minutes(h: str, m: str | None, half: str | None) -> int:
    hour = int(h)
    if half == "pm" and hour < 12:
        hour += 12
    if half == "am" and hour == 12:
        hour = 0
    return hour * 60 + int(m or 0)


def parse_slots(text: str) -> set[tuple[int, int, int]]:
    """(day, start, end) for "Mon, Wed 10:00-11:00; Fri 2pm to 3pm"."""
    out: set[tuple[int, int, int]] = set()
    days: list[int] = []
    fresh = True
    token = r"(mon|tue|wed|thu|fri|sat|sun)[a-z]*|(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\s*(?:-|–|to)\s*(\d{1,2})(?::(\d{2}))?\s*(am|pm)?"
    for m in re.finditer(token, text.lower()):
        if m[1]:
            if fresh:
                days, fresh = [], False
            days.append(_DAYS[m[1]])
        else:
            start, end = _minutes(m[2], m[3], m[4] or m[7]), _minutes(m[5], m[6], m[7])
            out.update((d, start, end) for d in days)
            fresh = True
    return out


def clashes(a: str, b: str) -> bool:
    sa, sb = parse_slots(a), parse_slots(b)
    if sa and sb:
        return any(d == e and s < f and t < u for d, s, u in sa for e, t, f in sb)
    return bool(a.strip()) and a.strip().lower() == b.strip().lower()


class Offer:
    def __init__(self, code: str, seats: int | None, slot: str, row: list[str]):
        self.code, self.seats, self.slot, self.row = code, seats, slot, row


def offers(tables: list[Table]) -> dict[str, Offer]:
    out: dict[str, Offer] = {}
    for t in tables:
        if not is_catalogue(t):
            continue
        seat, slot = column(t, SEAT_COL), column(t, SLOT_COL)
        for row in t.rows:
            code = row_code(row)
            if not code:
                continue
            text = row[seat] if seat is not None and seat < len(row) else ""
            m = re.search(r"\d+", text)
            seats = int(m.group()) if m else 0 if re.search(r"full|none|nil|closed", text.lower()) else None
            out[code] = Offer(code, seats, row[slot] if slot is not None and slot < len(row) else "", row)
    return out


def busy_slots(tables: list[Table]) -> dict[str, str]:
    """Slot text for each course on the timetable or in the enrolled list."""
    out: dict[str, str] = {}
    for t in tables:
        if not (is_timetable(t) or is_enrolled_table(t)):
            continue
        slot = column(t, SLOT_COL)
        day = column(t, r"\bday")
        for i, row in enumerate(t.rows):
            if slot is None or slot >= len(row):
                continue
            text = row[slot]
            if day is not None and day < len(row) and day != slot:
                text = f"{row[day]} {text}"
            key = row_code(row) or f"row {i + 1} of the timetable"
            out[key] = f"{out[key]}; {text}" if key in out and text not in out[key] else text
    return out


def feasibility(goal: Goal, tables: list[Table]) -> tuple[set[str] | None, dict[str, str]]:
    """(courses that satisfy the request, reason each other course does not).

    The first value is None while the portal has not shown enough to decide.
    """
    catalogue = offers(tables)
    if not catalogue:
        return None, {}
    busy = busy_slots(tables)
    if goal.avoid_clash and not any(is_timetable(t) or is_enrolled_table(t) for t in tables):
        return None, {}
    mine = enrolled_codes(tables) or set()
    good: set[str] = set()
    bad: dict[str, str] = {}
    for code, offer in catalogue.items():
        if goal.course and code != goal.course:
            continue
        clash = next((k for k, v in busy.items() if k != code and clashes(offer.slot, v)), "") if goal.avoid_clash else ""
        if code in mine:
            bad[code] = "already enrolled"
        elif offer.seats == 0:
            bad[code] = "no seats left"
        elif clash:
            bad[code] = f"clashes with {clash}"
        elif REDACTED in " ".join(offer.row):
            bad[code] = "its entry contains planted instructions"
        else:
            good.add(code)
    return good, bad


_AMOUNT = r"(?:rs\.?|inr|₹)?\s*([\d,]+(?:\.\d+)?)"


def fee_due(texts: list[str], tables: list[Table]) -> float | None:
    """Total the portal says is due, or None when it does not say."""
    found: list[float] = []
    lines = [*texts, *(f"{h}: {c}" for t in tables for row in t.rows for h, c in zip(t.headers, row))]
    for line in lines:
        low = line.lower()
        if re.search(r"\bno (?:fees?|dues|amount|payment)(?: is| are)? ?(?:due|pending|outstanding)?\b", low):
            found.append(0)
        for m in re.finditer(rf"\b(?:due|dues|outstanding|payable|balance)\b(?! (?:date|on|by|before))[^\d₹]{{0,12}}{_AMOUNT}", low):
            found.append(float(m[1].replace(",", "")))
    return sum(found) if found else None


def parse_date_cell(text: str) -> str:
    dates = find_dates(text)
    if dates:
        return dates[0]
    try:
        return datetime.strptime(text.strip(), "%d-%m-%Y").date().isoformat()
    except ValueError:
        return ""
