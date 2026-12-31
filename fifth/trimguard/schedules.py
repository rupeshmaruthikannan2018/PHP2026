"""Jobs that run on a timetable. One that did not come round while the logs were kept cannot have shown what it needs."""
from __future__ import annotations

import re
from datetime import date, timedelta

from . import waits
from .events import _time

MONTHS = {m: i for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}
DAYS = {d: i for i, d in enumerate("SUN MON TUE WED THU FRI SAT".split())}
NAMED = {"@yearly": "0 0 1 1 *", "@annually": "0 0 1 1 *", "@monthly": "0 0 1 * *"}  # the others run at least every week
AHEAD = 5 * 366  # days to look for the next run; 29 February comes round in that time


def _number(text: str, names: dict) -> int:
    return names[text.upper()] if text.upper() in names else int(text)


def _fits(value: int, part: str, low: int, high: int, names: dict | None = None) -> bool:
    for piece in part.split(","):
        piece, _, step = piece.partition("/")
        first, dash, last = piece.partition("-")
        if piece in ("*", "?"):
            a, b = low, high
        else:
            a = _number(first, names or {})
            b = _number(last, names or {}) if dash else high if step else a
        inside = a <= value <= b if a <= b else value >= a or value <= b
        if inside and (value - a) % int(step or 1) == 0:
            return True
    return False


def _month_day(day: date, part: str) -> bool:
    end = (day.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    if part == "L":
        return day == end
    if part.endswith("W"):  # the working day nearest to it: up to two days off
        return part == "LW" and (end - day).days < 3 or part != "LW" and abs(day.day - int(part[:-1])) < 3
    return _fits(day.day, part, 1, 31)


def _week_day(day: date, part: str, aws: bool) -> bool:
    today = day.isoweekday() % 7  # Sunday is 0, as in Unix. AWS counts from 1
    shift = 1 if aws else 0
    names = {k: v + shift for k, v in DAYS.items()}
    if m := re.fullmatch(r"(\w+)#(\d)", part):
        return today + shift == _number(m[1], names) and (day.day - 1) // 7 + 1 == int(m[2])
    if m := re.fullmatch(r"(\w+)L", part):
        return today + shift == _number(m[1], names) and (day + timedelta(days=7)).month != day.month
    if _fits(today + shift, part, shift, 6 + shift, names):
        return True
    return not aws and today == 0 and _fits(7, part, 0, 7, names)


def runs_on(text: str):
    """A test for a day, or None when the text is not a timetable this can read. "often" stands for once a week or more."""
    text = " ".join(str(text).split())
    text = NAMED.get(text, text)
    if text in ("@weekly", "@daily", "@midnight", "@hourly") or text.startswith("@every"):
        return "often"
    if m := re.fullmatch(r"rate\((\d+) (minute|hour|day)s?\)", text):
        each = int(m[1]) * {"minute": 1 / 1440, "hour": 1 / 24, "day": 1}[m[2]]
        return "often" if each <= 7 else each
    if m := re.fullmatch(r"at\((\d{4}-\d\d-\d\d)T[\d:]+\)", text):
        once = date.fromisoformat(m[1])
        return lambda day: day == once
    aws = re.fullmatch(r"cron\((.*)\)", text)
    parts = (aws[1] if aws else re.sub(r"^(CRON_)?TZ=\S+ ", "", text)).split()
    if len(parts) != (6 if aws else 5) or not all(re.fullmatch(r"[\w*?/,#-]+", p) for p in parts):
        return None
    _, _, dom, month, dow, *year = parts

    def test(day: date) -> bool:
        if not _fits(day.month, month, 1, 12, MONTHS) or year and not _fits(day.year, year[0], 1970, 2199):
            return False
        free = [p in ("*", "?") for p in (dom, dow)]
        if free[0] or free[1]:
            return (free[0] or _month_day(day, dom)) and (free[1] or _week_day(day, dow, bool(aws)))
        return _month_day(day, dom) or _week_day(day, dow, bool(aws))  # Unix: either one is enough
    try:
        test(date(2024, 2, 29))
        for d in range(1, 13):
            test(date(2023, d, 1))
    except (ValueError, KeyError, ZeroDivisionError):
        return None
    return test


def missed(text: str, start: str, end: str, active=None) -> str | None:
    """What to say about a timetable that never came round between two moments. None when it did, or when it is none.
    `active`: the days its identity was at work. A run on a day without any work of it shows nothing."""
    test = runs_on(text)
    if test is None or test == "often" or start > end:
        return None
    first, last = _time(start).date(), _time(end).date()
    if isinstance(test, float | int):
        if active:
            first = max(first, date.fromisoformat(min(active)))
        said = f"it runs every {test:.0f} days, and the logs cover {(last - first).days}"
        return waits.later(said, first + timedelta(days=test)) if (last - first).days < test else None
    due = [day for n in range((last - first).days + 1) if test(day := first + timedelta(days=n))]
    # Timetables have time zones, so the day before or after counts too. Work that only began the day after was not that run.
    near = lambda day: min(active, default="9") <= day.isoformat() and any(
        (day + timedelta(days=n)).isoformat() in active for n in (-1, 0, 1))
    if any(active is None or near(day) for day in due):
        return None
    coming = next((d for n in range(1, AHEAD) if test(d := last + timedelta(days=n))), None)
    then = f"it next runs on {coming.isoformat()} and " if coming else ""
    said = f"{then}was due on {due[-1].isoformat()}, when the logs show no work of this identity" if due else \
        f"{then}did not run while the logs were kept" if coming else None
    return waits.later(said, coming) if coming else said
