"""Turn date words into time ranges, always relative to a given moment, never to the wall clock."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

MONTHS = {
    m: i + 1
    for i, m in enumerate(
        "january february march april may june july august september october november december".split()
    )
}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})
MONTHS["sept"] = 9
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
_COUNT = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
          "seven": 7, "eight": 8, "nine": 9, "ten": 10, "few": 3, "couple of": 2}

Range = tuple[float, float]


def to_epoch(value: float | int | str | datetime) -> float:
    """Accept seconds, an ISO string or a datetime. Times without a zone are read as UTC."""
    if isinstance(value, bool):
        raise TypeError("a time cannot be a boolean")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime):
        raise ValueError("the time must be a date or a number of seconds")
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.timestamp()


def iso(epoch: float | None) -> str | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, UTC).isoformat(timespec="seconds")


def _day(d: datetime, days: int = 1) -> Range:
    start = d.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.timestamp(), (start + timedelta(days=days)).timestamp()


def _month(year: int, month: int) -> Range:
    start = datetime(year, month, 1, tzinfo=UTC)
    end = datetime(year + month // 12, month % 12 + 1, 1, tzinfo=UTC)
    return start.timestamp(), end.timestamp()


def _year(year: int) -> Range:
    return (datetime(year, 1, 1, tzinfo=UTC).timestamp(),
            datetime(year + 1, 1, 1, tzinfo=UTC).timestamp())


def find_range(text: str, now: float) -> Range | None:
    """The first explicit time reference in the text, or None. It never guesses one."""
    t = text.lower()
    ref = datetime.fromtimestamp(now, UTC)
    try:
        if m := re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", t):
            return _day(datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=UTC))
        m = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?(?: of)? ({_MONTH})\b,?(?: (\d{{4}}))?", t)
        if m:
            return _day(datetime(int(m[3] or ref.year), MONTHS[m[2]], int(m[1]), tzinfo=UTC))
        m = re.search(rf"\b({_MONTH}) (\d{{1,2}})(?:st|nd|rd|th)?\b,?(?: (\d{{4}}))?", t)
        if m:
            return _day(datetime(int(m[3] or ref.year), MONTHS[m[1]], int(m[2]), tzinfo=UTC))
        if m := re.search(rf"\b({_MONTH}),? (\d{{4}})\b", t):
            return _month(int(m[2]), MONTHS[m[1]])
        # "may" and "march" are also ordinary words, so a bare month needs a preposition.
        if m := re.search(rf"\b(?:in|during|since|last|this) ({_MONTH})\b", t):
            month = MONTHS[m[1]]
            return _month(ref.year if month <= ref.month else ref.year - 1, month)
        if m := re.search(r"\b(?:in|during|since) ((?:19|20)\d{2})\b", t):
            return _year(int(m[1]))
    except ValueError:  # such as 31 February
        return None
    if "day before yesterday" in t:
        return _day(ref - timedelta(days=2))
    for word, delta in (("yesterday", -1), ("last night", -1), ("today", 0), ("tonight", 0),
                        ("this morning", 0), ("tomorrow", 1)):
        if re.search(rf"\b{word}\b", t):
            return _day(ref + timedelta(days=delta))
    if m := re.search(r"\blast (" + "|".join(_DAYS) + r")\b", t):
        back = (ref.weekday() - _DAYS.index(m[1])) % 7 or 7
        return _day(ref - timedelta(days=back))
    m = re.search(r"\b(\d{1,3}|a|an|one|two|three|four|five|six|seven|eight|nine|ten|(?:a )?few|"
                  r"(?:a )?couple of) (day|week|month|year)s? ago\b", t)
    if m:
        n = int(m[1]) if m[1].isdigit() else _COUNT[re.sub(r"^a (?=few|couple)", "", m[1])]
        if m[2] == "day":
            return _day(ref - timedelta(days=n))
        if m[2] == "week":
            return _day(ref - timedelta(days=7 * n + 3), 7)
        if m[2] == "year":
            return _year(ref.year - n) if ref.year > n else None
        total = ref.year * 12 + ref.month - 1 - n
        return _month(total // 12, total % 12 + 1) if total >= 12 else None
    if re.search(r"\b(?:last|past) week\b", t):
        return _day(ref - timedelta(days=ref.weekday() + 7), 7)
    if re.search(r"\bthis week\b", t):
        return _day(ref - timedelta(days=ref.weekday()), 7)
    if re.search(r"\blast weekend\b", t):
        return _day(ref - timedelta(days=ref.weekday() + 2), 2)
    if re.search(r"\blast month\b", t):
        return _month(ref.year - (ref.month == 1), ref.month - 1 or 12)
    if re.search(r"\blast year\b", t):
        return _year(ref.year - 1)
    return None
