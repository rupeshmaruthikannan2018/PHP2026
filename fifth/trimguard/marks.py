"""Comments that protect something, such as `trimguard:keep` or `trimguard:keep until 2027-03-31`."""
from __future__ import annotations

import re
from datetime import date, datetime

KEEP = "trimguard:keep"
_KEEP = re.compile(re.escape(KEEP) + r"(?:\s+until\s+(\S+))?", re.I)


def day(value) -> date | None:
    """A date from a settings file or a comment. Something that is not one is an error, not an endless exception."""
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip().rstrip(".,;:)*/"))
    except ValueError:
        raise ValueError(f"{value} is not a date. Write it as 2027-03-31") from None


def active(text: str, today: date) -> int:
    """How many marks in this text still hold."""
    return sum(not (until := day(m[1])) or until >= today for m in _KEEP.finditer(text))


def ended(text: str, today: date) -> str:
    """The date a mark in this text ran out, if none is left."""
    gone = [until for m in _KEEP.finditer(text) if (until := day(m[1])) and until < today]
    return str(max(gone)) if gone and not active(text, today) else ""


def given_back(when: str) -> str:
    """The mark for a permission that --restore put back. `when` is the last time it was refused."""
    return f"{KEEP}: given back on {when[:10]} after the call was refused"
