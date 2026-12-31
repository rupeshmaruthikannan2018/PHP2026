"""Remember who used what between runs, so evidence outlives the log retention."""
from __future__ import annotations

import gzip
import json
from collections import Counter, defaultdict
from datetime import timedelta
from pathlib import Path

from .events import Usage, _time

VERSION = 1
FORGET_DAYS = 400


def save(usage: Usage, path: Path):
    """One compact file. It names identities and resources, so store it like the logs themselves."""
    data = {
        "version": VERSION, "start": usage.start, "end": usage.end, "events": usage.events,
        "used": [[p, a, r, n, usage.first[p, a, r], usage.last[p, a, r]]
                 for (p, a, r), n in sorted(usage.seen.items(), key=str)],
        "refused": [[*k, when] for k, when in sorted(usage.refused.items(), key=str)],
        "unmapped": {p: dict(c) for p, c in usage.unmapped.items()}, "anonymous": dict(usage.anonymous),
        "dates": sorted(usage.dates), "regions": sorted(usage.regions), "shown_since": usage.shown_since,
        "aliases": usage.aliases, "worn": usage.worn, "born": usage.born,
        "barred": [[*k, when] for k, when in sorted(usage.barred.items())], "looked_up": usage.looked_up,
        "active": {p: sorted(days) for p, days in usage.active.items()}, "recorded": usage.recorded}
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(path.name + ".new")
    # No time stamp or file name inside, so the same usage always gives the same bytes.
    with open(fresh, "wb") as raw, gzip.GzipFile("", "wb", mtime=0, fileobj=raw) as fh:
        fh.write(json.dumps(data, sort_keys=True).encode())
    fresh.replace(path)  # a run that is stopped half way leaves the old file whole


def load(path: Path) -> Usage:
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
        if data["version"] != VERSION:
            raise ValueError(f"version {data['version']}")
        u = Usage(events=data["events"], start=data["start"], end=data["end"], anonymous=Counter(data["anonymous"]),
                  dates=set(data["dates"]), regions=set(data["regions"]), shown_since=data["shown_since"],
                  aliases=data.get("aliases") or {}, worn=data.get("worn") or {}, born=data.get("born") or {},
                  looked_up=data.get("looked_up", False),
                  unmapped=defaultdict(Counter, {p: Counter(c) for p, c in data["unmapped"].items()}))
        for p, a, r, n, first, last in data["used"]:
            u.seen[p, a, r], u.first[p, a, r], u.last[p, a, r] = n, first, last
        for p, a, r, when in data["refused"]:
            u.refused[p, a, r] = when
        u.active = {p: set(days) for p, days in (data.get("active") or {}).items()}
        u.recorded = data.get("recorded", 0 if u.looked_up else u.events)
        for (p, _, _), first in u.first.items() if "active" not in data else ():  # written by an older version
            u.active.setdefault(p, set()).add(first[:10])
        for (p, _, _), last in u.last.items() if "active" not in data else ():
            u.active.setdefault(p, set()).add(last[:10])
        u.barred = {(p, a): when for p, a, when in data.get("barred") or ()}
        return u
    except (OSError, EOFError, ValueError, KeyError, TypeError) as err:
        raise ValueError(f"{path} is not a history file this version can read ({err})") from None


def combine(old: Usage, new: Usage, forget_days: float = FORGET_DAYS) -> Usage:
    """Join two views that may overlap. Counts take the larger one, so no call is counted twice."""
    seen = {k: max(old.seen.get(k, 0), new.seen.get(k, 0)) for k in {**old.seen, **new.seen}}
    anonymous = {k: max(old.anonymous[k], new.anonymous[k]) for k in {**old.anonymous, **new.anonymous}}
    events, denied, malformed, nameless = max(old.events, new.events), new.denied, new.malformed, new.nameless
    old.merge(new)
    old.seen, old.anonymous = Counter(seen), Counter(anonymous)
    old.events, old.denied, old.malformed, old.nameless = events, denied, malformed, nameless
    old.recorded = min(old.recorded, events)
    if not old.end:
        return old
    limit = (_time(old.end) - timedelta(days=forget_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    if old.start < limit:
        old.start = limit
        for k in [k for k, last in old.last.items() if last < limit]:
            del old.seen[k], old.first[k], old.last[k]
        old.first = {k: max(v, limit) for k, v in old.first.items()}
        old.refused = {k: v for k, v in old.refused.items() if v >= limit}
        old.barred = {k: v for k, v in old.barred.items() if v >= limit}
        old.worn = {k: v for k, v in old.worn.items() if v >= limit}
        old.active = {p: some for p, days in old.active.items() if (some := {d for d in days if d >= limit[:10]})}
        old.dates = {d for d in old.dates if d >= limit[:10]}
        old.shown_since = {k: max(v, limit) for k, v in old.shown_since.items()}
    return old
