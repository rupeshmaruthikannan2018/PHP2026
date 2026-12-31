"""Recognize the time of day in what a program saw, because in a replay it is always a different one.

An agent that lists a folder is shown when each file was written. In a replay
those files are new. Such a difference means nothing, but only if both texts
name the moment they were made: any other date is part of the task and counts.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()  # as programs print them without a language set
DAYS = "Mon|Tue|Wed|Thu|Fri|Sat|Sun"
CLOCK = r"(?P<{0}h>\d\d):(?P<{0}m>\d\d)(?::(?P<{0}s>\d\d)(?:[.,]\d+)?)?"
MOMENT = re.compile(
    r"(?<![\w.:-])(?:"
    r"(?P<year>\d{4})-(?P<month>\d\d)-(?P<day>\d\d)(?:[T ]" + CLOCK.format("i") + r"(?: ?(?:Z|[+-]\d\d:?\d\d))?)?"
    rf"|(?:(?:{DAYS}) )?(?P<name>{'|'.join(MONTHS)}) +(?P<date>\d\d?) " + CLOCK.format("n") + r"(?: [A-Z]{3,4})?(?: \d{4})?"
    r"|" + CLOCK.format("c") +
    r"|(?P<epoch>1\d{9})(?:\.\d+)?"
    r")(?![\w:-])")


def without_now(value: Any, first: float, last: float) -> Any:
    """The same value with every mention of a moment between first and last taken out."""
    if isinstance(value, dict):
        return {k: without_now(v, first, last) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [without_now(v, first, last) for v in value]
    if not isinstance(value, str):
        return value
    return MOMENT.sub(lambda m: "~now~" if _between(m, first, last) else m[0], value)


def _between(m: re.Match, first: float, last: float) -> bool:
    if m["epoch"]:
        return first <= int(m["epoch"]) <= last
    for zone in (None, timezone.utc):  # programs print one or the other
        start, end = (datetime.fromtimestamp(t, zone).replace(tzinfo=None) for t in (first, last))
        start = start.replace(second=0, microsecond=0)
        for day in {start.date(), end.date()}:
            if m["year"] and (int(m["year"]), int(m["month"]), int(m["day"])) != (day.year, day.month, day.day):
                continue
            if m["name"] and (MONTHS.index(m["name"]) + 1, int(m["date"])) != (day.month, day.day):
                continue
            hour, minute, second = next(((m[k + "h"], m[k + "m"], m[k + "s"]) for k in "inc" if m[k + "h"]), (None,) * 3)
            if hour is None:
                return True
            if int(hour) > 23 or int(minute) > 59:
                return False
            at = datetime(day.year, day.month, day.day, int(hour), int(minute)) + timedelta(seconds=int(second or 0))
            if start <= at <= end:
                return True
    return False
