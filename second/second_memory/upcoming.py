"""What is coming up: dates in the owner's trusted notes, as a list and as calendar entries.

A date without a year means the next one after the note was written. Whether "on 4 May" lies ahead or tells about the past
is judged from the whole sentence. Text from outside never gets on the list, so an email cannot invent a deadline.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from .memory import Item, Memory
from .shorthand import asks
from .text import content_tokens, normalise, sentences
from .timeparse import MONTHS

_MONTHS = dict(MONTHS)
for names in (
    "जनवरी फरवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्टूबर नवंबर दिसंबर",
    "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितम्बर अक्तूबर नवम्बर दिसम्बर",
    "ஜனவரி பிப்ரவரி மார்ச் ஏப்ரல் மே ஜூன் ஜூலை ஆகஸ்ட் செப்டம்பர் அக்டோபர் நவம்பர் டிசம்பர்",
):
    _MONTHS |= {m: n for n, m in enumerate(names.split(), 1)}
_WEEKDAYS = {
    w: n
    for n, names in enumerate(
        (
            "monday mon somvar somwar thingal thingalkizhamai सोमवार திங்கள் திங்கட்கிழமை",
            "tuesday tue tues mangalvar mangalwar sevvai chevvai मंगलवार செவ்வாய் செவ்வாய்க்கிழமை",
            "wednesday wed budhvar budhwar budhan बुधवार புதன் புதன்கிழமை",
            "thursday thu thurs guruvar guruwar vyazhan viyalan गुरुवार வியாழன் வியாழக்கிழமை",
            "friday fri shukravar shukrawar velli vellikizhamai velli_kizhamai शुक्रवार வெள்ளி வெள்ளிக்கிழமை",
            "saturday sat shanivar shaniwar sani sanikizhamai शनिवार சனி சனிக்கிழமை",
            "sunday sun ravivar raviwar itvaar itwaar nyayiru gnayiru रविवार ஞாயிறு ஞாயிற்றுக்கிழமை",
        )
    )
    for w in names.split()
}
# Short names that are also ordinary words count only after "on", "next" or "this".
_SHORT = {"mon", "tue", "tues", "wed", "thu", "thurs", "fri", "sat", "sun", "velli", "sani"}


def _any(words: Any) -> str:
    return "|".join(sorted(map(re.escape, words), key=len, reverse=True))


# \b does not work after the vowel signs of Indian scripts.
_L, _R = r"(?<![^\W_])", r"(?![^\W_]|[\u0900-\u0903\u093a-\u094f\u0b82\u0bbe-\u0bcd])"
_M = _any(_MONTHS)
_YEAR = r"(?:,? (?P<y>20\d\d))?"
_PLAIN = re.compile(
    rf"(?<!\d)(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?: of)? (?P<m>{_M}){_R}{_YEAR}|"
    rf"{_L}(?P<m2>{_M}) (?P<d2>\d{{1,2}})(?:st|nd|rd|th)?(?![\d:]){_YEAR.replace('<y>', '<y2>')}",
    re.I,
)
_ISO = re.compile(r"(?<!\d)(20\d\d)-(\d\d)-(\d\d)(?!\d)")
_FIGURES = re.compile(r"(?<![\d/.-])(\d{1,2})[/.-](\d{1,2})[/.-]((?:20)?\d\d)(?![\d/-])")  # the day comes first
_NTH = re.compile(r"\b(?:on|by|due|before)(?: the)? (?P<d>\d{1,2})(?:st|nd|rd|th)\b", re.I)
_MONTHLY = re.compile(
    r"\b(?:every|each) month\b|\bmonthly\b|har mah(?:ee|i)ne|हर महीने|maasam ?maasam|மாதம்தோறும்|ஒவ்வொரு மாதமும்", re.I
)
_EVERY_DAY = _any(w for w in _WEEKDAYS if w not in _SHORT)
_WEEKLY = re.compile(
    rf"(?:every|each|har|हर|ஒவ்வொரு) (?P<w>{_EVERY_DAY}){_R}|{_L}(?:on )?(?P<w2>(?:mon|tues|wednes|thurs|fri|satur|sun)day)s\b",
    re.I,
)
_ON_DAY = re.compile(rf"{_L}(?:(?P<how>on|next|this|coming|by|adutha|agle|अगले|அடுத்த|varra) )?(?P<w>{_any(_WEEKDAYS)}){_R}", re.I)
_YEARLY = re.compile(r"birthday|b'?day|anniversary|\bborn\b|every year|janam ?din|pirandha ?naal|जन्मदिन|सालगिरह|பிறந்த ?நாள்", re.I)
_NEAR = [
    (re.compile(p, re.I), days)
    for p, days in (
        (r"\bday after tomorrow\b|\bnaalai?(?:ki)? ?(?:marunaal|kazhichu)|நாளை மறுநாள்|\bnaalaan?(?:iku|aiku)\b|\bparso\b|परसों", 2),
        (rf"\b(?:tomorrow|tmrw|tmw|tomo|naal+ai(?:k+u|ki)?|nal+ai(?:k+u|ki)?|nalaiku)\b|நாளை(?:க்கு)?{_R}|\bkal\b|{_L}कल{_R}", 1),
        (rf"\b(?:today|tonight|inni(?:k+u|ki)|aaj)\b|{_L}आज{_R}|இன்று|இன்னைக்கு", 0),
    )
]
_NUMBER = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6}
_IN = re.compile(r"\bin (?P<n>\d{1,3}|" + _any(_NUMBER) + r") (?P<what>day|week)s?\b(?! (?:ago|old))", re.I)
_CLOCK = re.compile(
    r"(?<![\d:])(?P<h>[01]?\d|2[0-3])(?:[:.](?P<min>[0-5]\d))? ?(?P<half>am|pm|a\.m\.?|p\.m\.?)(?![a-z])|"
    r"(?<![\d:])(?P<h2>1[3-9]|2[0-3]|0\d):(?P<min2>[0-5]\d)(?![\d:])",
    re.I,
)
# Used when there is no model to judge the sentence.
_PAST = re.compile(
    r"\b(?:was|were|had|went|did|got|came|left|bought|sold|broke|moved|started|joined|passed|died|finished|ago|since|last|"
    r"yesterday|stolen|lost|paid|poch?u|panniten|poitten|gaya|gayi|gaye|tha|thi|the hum|kiya)\b|"
    r"था|थी|गया|गई|गए|ேன்[.!]?$|\w+ed on\b",
    re.I,
)


@dataclass(frozen=True)
class Coming:
    id: str
    text: str  # the sentence with the date
    day: str  # 2027-01-05
    at: str  # "17:30" when the note says so without doubt, else ""
    every: str  # "", "week", "month" or "year"
    days: int  # from today


def _next(day: int, month: int, start: date) -> date | None:
    for year in range(start.year, start.year + 9):  # 29 February can be eight years away
        try:
            if (found := date(year, month, day)) >= start:
                return found
        except ValueError:
            continue
    return None


def _nth(day: int, start: date) -> date | None:
    if not 1 <= day <= 31:
        return None
    for n in range(12):
        month = start.month - 1 + n
        try:
            if (found := date(start.year + month // 12, month % 12 + 1, day)) >= start:
                return found
        except ValueError:
            continue
    return None


def find(sentence: str, said: date, today: date) -> tuple[date, str, str] | None:
    """The next day a sentence points to, how often it returns, and the words that say so."""
    s = normalise(sentence)
    later = max(said, today)
    try:
        if m := _ISO.search(s):
            return date(int(m[1]), int(m[2]), int(m[3])), "", m[0]
        if m := _FIGURES.search(s):
            return date(int(m[3]) % 100 + 2000, int(m[2]), int(m[1])), "", m[0]
        if m := _PLAIN.search(s):
            day, month = int(m["d"] or m["d2"]), _MONTHS[(m["m"] or m["m2"]).lower()]
            year = m["y"] or m["y2"]
            yearly = bool(_YEARLY.search(s))
            if year and not yearly:
                return date(int(year), month, day), "", m[0]
            found = _next(day, month, later if yearly else said)
            return (found, "year" if yearly else "", m[0]) if found else None
    except ValueError:  # 31 February
        return None
    if m := _NTH.search(s):
        monthly = bool(_MONTHLY.search(s))
        found = _nth(int(m["d"]), later if monthly else said)
        return (found, "month" if monthly else "", m[0]) if found else None
    if m := _WEEKLY.search(s):
        wanted = _WEEKDAYS[(m["w"] or m["w2"]).lower()]
        return later + timedelta((wanted - later.weekday()) % 7), "week", m[0]
    for pattern, days in _NEAR:
        if m := pattern.search(s):
            return said + timedelta(days), "", m[0]
    if m := _IN.search(s):
        n = int(m["n"]) if m["n"].isdigit() else _NUMBER[m["n"].lower()]
        return said + timedelta(n * (7 if m["what"].lower() == "week" else 1)), "", m[0]
    for m in _ON_DAY.finditer(s):
        name = m["w"].lower()
        if name in _SHORT and not m["how"]:
            continue
        return said + timedelta((_WEEKDAYS[name] - said.weekday()) % 7 or 7), "", m[0]
    return None


def clock(sentence: str) -> str:
    """A time that can mean only one thing. "At 5" may be morning or evening, so it is left to the reader."""
    m = _CLOCK.search(normalise(sentence))
    if not m:
        return ""
    if m["h2"]:
        return f"{m['h2']}:{m['min2']}"
    hour = int(m["h"])
    if not 1 <= hour <= 12:
        return ""
    return f"{hour % 12 + (12 if m['half'].lower().startswith('p') else 0):02d}:{m['min'] or '00'}"


def _score(memory: Memory, question: str, sentence: str) -> float:
    if (question, sentence) not in memory.judged and memory.mind:
        memory.judged[question, sentence] = memory.mind.judge(question, sentence).score
    return memory.judged[question, sentence]


def _ahead(memory: Memory, sentence: str, every: str) -> bool:
    if every:
        return True
    if memory.mind:
        return _score(memory, "ahead", sentence) >= 0.45
    return not _PAST.search(sentence)


def _event_words(sentence: str) -> set[str]:
    """What a sentence is about, without its dates, times and the words that say a plan changed."""
    s = normalise(sentence)
    for pattern in (_ISO, _FIGURES, _PLAIN, _NTH, _WEEKLY, _MONTHLY, _ON_DAY, _CLOCK, *(p for p, _ in _NEAR), _IN):
        s = pattern.sub(" ", s)
    return {w for w in content_tokens(s) if not w.isdigit()}


MORE = 0.1
_CHANGE = re.compile(
    r"\b(?:mov|shift|cancel|postpon|resched|prepon|push|chang|off|instead|now|no longer|not|over|done|paid)", re.I
)


def _undated(sentence: str) -> str:
    """The same sentence about some Friday: whether it tells of a change must not hang on which date it names."""
    s = normalise(sentence)
    for pattern in (_ISO, _FIGURES, _PLAIN):
        s = pattern.sub("Friday", s)
    return re.sub(r"\b(?:at )?" + _CLOCK.pattern, "", s, flags=re.I).strip()


def _change(memory: Memory, sentence: str, earlier: str) -> str:
    """Does a later note move a plan, call it off, or neither? Two classes in one week are two plans, so the later note has to
    sound more like a change than the earlier one does."""
    if not memory.mind:
        if not _CHANGE.search(sentence):
            return ""
        over = re.search(r"cancel|\boff\b|no longer|\bnot\b|\bover\b|\bdone\b|\bpaid\b", sentence, re.I)
        return "called off" if over else "moved"
    sentence, earlier = _undated(sentence), _undated(earlier)
    sure = {name: _score(memory, name, sentence) for name in ("moved", "called off")}
    best = max(sure, key=lambda name: sure[name])
    return best if sure[best] >= 0.5 and sure[best] >= _score(memory, best, earlier) + MORE else ""


def _new_day(sentence: str, old: str, said: date, today: date) -> tuple[date, str, str] | None:
    """The day a plan moved to: "from 5 to 12 January", "can't do Friday, coming Monday"."""
    for part in reversed(re.split(r"[,;]|\b(?:to|but|and|so|until|now)\b", sentence)):
        if (found := find(part, said, today)) and found[0].isoformat() != old:
            return found
    found = find(sentence, said, today)
    return found if found and found[0].isoformat() != old else None


def coming(
    memory: Memory,
    space: str,
    *,
    days: int = 60,
    minutes: int = 0,
    limit: int = 50,
    visible: Callable[[Item], bool] | None = None,
) -> list[Coming]:
    """What the owner's notes say about the next ``days`` days. ``minutes`` is how far the owner's clock is ahead of UTC."""
    shift = timedelta(minutes=max(-900, min(900, minutes)))
    today = (datetime.fromtimestamp(memory.clock(), UTC) + shift).date()
    items = memory.items(space, limit=10**9)
    replaced = _replaced(items)
    done = memory.done(space)
    trust = {i.id: i.trust for i in items}  # what an assistant wrote never moves or calls off the owner's own plan
    # Oldest first, so that a later note can move or call off what an earlier one said.
    notes = [
        (i, s)
        for i in reversed(items)
        if i.status == "active"
        and i.kind not in ("fact", "procedure", "summary")
        and not i.superseded_by
        and not memory.policy.outside(i.trust)
        for s in sentences(i.text)
        if not asks(s)
    ]
    plans: list[tuple[set[str], Coming]] = []
    for item, sentence in notes:
        about = _event_words(sentence)
        # More than half of its words, so that "physics exam" does not move "maths exam".
        earlier = [p for p in plans if len(p[0] & about) > 0.5 * len(p[0])]
        nearest = max(earlier, key=lambda p: len(p[0] & about) / len(p[0] | about)) if earlier else None
        change = _change(memory, sentence, nearest[1].text) if nearest and item.trust >= trust[nearest[1].id] else ""
        said = (datetime.fromtimestamp(item.valid_from, UTC) + shift).date()
        found = None
        if nearest and change:
            found = _new_day(sentence, nearest[1].day, said, today)
            if found and change == "called off" and found[0] <= said:  # "paid the bill today"
                found = None
            if found or change == "called off":
                plans.remove(nearest)
        moved = found is not None
        if not found and change != "called off":
            found = find(sentence, said, today)
        if not found:
            continue
        day, every, words = found
        if any(words.lower() in v for v in replaced.get(item.id, ())):  # "my exam is on 2 April", then "it is on 9 April"
            continue
        if not moved and not 0 <= (day - today).days <= days:
            continue
        with_year = bool(re.search(r"(?<!\d)20\d\d(?!\d)|[/.-]\d\d$", words)) and day > said
        if moved or with_year or _ahead(memory, sentence, every):
            entry = Coming(item.id, sentence, day.isoformat(), clock(sentence), every, (day - today).days)
            if nearest and nearest in plans and nearest[1].day == entry.day and nearest[0] <= about:
                if entry.at or not nearest[1].at:  # said again, with as much or more
                    plans.remove(nearest)
            plans.append((about, entry))
    # A note that says the same again is shown once, and only what may be seen is shown.
    seen: dict[tuple[str, str], Coming] = {}
    by_id = {i.id: i for i in items}
    for _, c in plans:
        if 0 <= c.days <= days and (c.id, c.day) not in done and (visible is None or visible(by_id[c.id])):
            seen.setdefault((c.text.lower(), c.day), c)
    return sorted(seen.values(), key=lambda c: (c.day, c.at or "99", c.text))[:limit]


def _replaced(items: list[Item]) -> dict[str, list[str]]:
    """For each note, the values that another note has replaced since."""
    parents = {i.id: i.parents for i in items if i.kind == "fact"}
    out: dict[str, list[str]] = {}
    for i in items:
        if i.kind == "fact" and i.superseded_by and not set(i.parents) & set(parents.get(i.superseded_by, ())):
            for p in i.parents:
                out.setdefault(p, []).append(i.value.lower())
    return out


def _escaped(text: str) -> str:
    return re.sub(r"([\\;,])", r"\\\1", re.sub(r"[\r\n]+", " ", text))


def _folded(line: str) -> str:
    """Calendar files allow 75 bytes in a line."""
    out, now = [], ""
    for c in line:
        if len((now + c).encode()) > 73:
            out.append(now)
            now = " "
        now += c
    return "\r\n".join([*out, now])


def calendar(entries: list[Coming], stamp: float) -> str:
    """An .ics file that any calendar opens. Times have no zone, which means the time where the phone is."""
    made = datetime.fromtimestamp(stamp, UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Second Memory//EN"]
    for c in entries:
        start = c.day.replace("-", "")
        when = f"DTSTART:{start}T{c.at.replace(':', '')}00" if c.at else f"DTSTART;VALUE=DATE:{start}"
        rule = {"week": "WEEKLY", "month": "MONTHLY", "year": "YEARLY"}.get(c.every)
        lines += [
            "BEGIN:VEVENT",
            f"UID:{c.id}-{start}@second-memory",
            f"DTSTAMP:{made}",
            when,
            *([f"RRULE:FREQ={rule}"] if rule else []),
            "SUMMARY:" + _escaped(c.text[:200]),
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            "DESCRIPTION:" + _escaped(c.text[:200]),
            "TRIGGER:" + ("-PT1H" if c.at else "-PT12H"),
            "END:VALARM",
            "END:VEVENT",
        ]
    return "\r\n".join(_folded(x) for x in [*lines, "END:VCALENDAR", ""])


def as_dicts(entries: list[Coming]) -> list[dict[str, Any]]:
    return [asdict(c) for c in entries]
