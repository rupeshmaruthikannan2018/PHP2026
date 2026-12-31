"""Move in from ChatGPT, Claude, Gemini or any other assistant.

Takes the list that these assistants print when asked what they remember, or their export (``conversations.json``, or the .zip
that holds it). Nothing is stored before the owner has seen it. Lines that tell an assistant what to do or whom to prefer are
marked, because a memory that was poisoned there must not move in here.
"""

from __future__ import annotations

import base64
import io
import json
import re
import zipfile
from dataclasses import dataclass
from typing import Any

from .chat import split_pasted
from .forgetting import is_question
from .links import prompts_in, read
from .memory import MAX_TEXT, Memory
from .screen import screen
from .text import normalise, sentences
from .timeparse import MONTHS, iso, to_epoch
from .trust import Origin

MAX_LINES = 1000
MAX_FOUND = 300  # from an export of chats; more than this nobody reads through
MAX_UNZIPPED = 200_000_000

_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_BULLET = re.compile(r"^\s*(?:[-*\u2022\u2013]|\d{1,3}[.)])\s+")
_DATE = re.compile(
    rf"^\s*[\[(]?(?P<iso>\d{{4}}-\d\d-\d\d)(?:[T ][\d:.Z+-]+)?[\])]?\s*(?:[-\u2013\u2014:|]\s*)?|"
    rf"^\s*[\[(]?(?P<m>{_MONTH})\.? (?P<d>\d{{1,2}}),? (?P<y>\d{{4}})[\])]?\s*(?:[-\u2013\u2014:|]\s*)?|"
    r"^\s*[\[(](?:unknown|no date|date unknown|n/?a)[^\])]*[\])]\s*(?:[-\u2013\u2014:|]\s*)?",
    re.I,
)
_USER = re.compile(r"^(?:the )?user(?P<own>'s)?\b ?", re.I)
_BE = {
    "is": "am",
    "has": "have",
    "does": "do",
    "was": "was",
    "isn't": "am not",
    "doesn't": "don't",
    "hasn't": "haven't",
    "goes": "go",
}
_SAME = {
    "previously",
    "currently",
    "also",
    "often",
    "usually",
    "always",
    "sometimes",
    "recently",
    "really",
    "regularly",
    "typically",
    "still",
    "never",
    "generally",
    "now",
    "strongly",
    "primarily",
    "mostly",
    "frequently",
    "actively",
}
_NOT_VERB = {"will", "would", "can", "could", "should", "may", "might", "had", "did"}
_LABEL = re.compile(r"^(?!note\b|user\b|http)([A-Za-z]+(?: [a-z]+){0,2}): (?!//)(\S.{0,80})$", re.I)
_ALONE = re.compile(
    r"^(?:is|has|was|lives|works|likes|prefers|enjoys|loves|wants|uses|speaks|studies|owns|plans|plays|needs|dislikes|hates|runs|"
    r"drives|treats|trusts|values|follows|avoids|considers|tends|goes|does|doesn't|takes|keeps|eats|drinks|reads|writes|teaches|"
    r"collects|supports|travels|cooks|grew|identifies|suffers|manages|rents|asked) ",
    re.I,
)


@dataclass(frozen=True)
class Entry:
    text: str
    at: str  # "" when the other assistant gave no date
    held: str  # why it is not ticked, or ""


def _verb(w: str) -> str:
    low = w.lower()
    if low in _BE:
        return _BE[low]
    if low in _NOT_VERB or not low.endswith("s") or low.endswith("ss"):
        return w
    if re.search(r"(?:ch|sh|ss|x|zz|o)es$", low):
        return w[:-2]
    return w[:-3] + "y" if re.search(r"[^aeiou]ies$", low) else w[:-1]


def first_person(text: str) -> str:
    """ "User lives in Pune with their wife" is "I live in Pune with my wife" once it is the owner's own memory."""
    if m := _LABEL.match(text):  # "Name: Farah Khan"
        return f"My {m[1][0].lower() + m[1][1:]} is {m[2]}"
    if _ALONE.match(text):  # "Lives in Leeds"
        text = "User " + text[0].lower() + text[1:]
    m = _USER.match(text)
    if not m:
        return text
    rest = text[m.end() :]
    if m["own"]:
        out = "My " + rest
    else:
        parts = rest.split(" ")
        n = next((k for k, w in enumerate(parts) if w.lower() not in _SAME), 0)
        parts[n] = _verb(parts[n])
        out = "I " + " ".join(parts)
        out = re.sub(r"\b(and|but|or) (" + "|".join(k for k in _BE if k != "was") + r")\b", lambda x: f"{x[1]} {_BE[x[2]]}", out)
    # "Their" means the owner as long as nobody else was named by a pronoun.
    out = re.sub(r"\b(?:the )?user's\b", "my", out, flags=re.I)
    out = re.sub(r"\b(?:the )?user\b", "I", out, flags=re.I)
    return re.sub(r"\btheir\b", "my", out)


def _held(memory: Memory, text: str) -> str:
    """Why a line should not move in. It is asked of the original words, before they are put in the first person."""
    if {f.name for f in screen(text)} & {"override", "role-spoof", "hidden-text", "encoded", "secrecy", "exfiltration"}:
        return "tries to steer the assistant"
    if memory.mind:
        # "User works at Apollo" sounds more like an order than "I work at Apollo", so both wordings are asked.
        said = [memory.mind.judge("plants", t).score for t in (text, first_person(text))]
        planted = sum(said) / 2 >= 0.45 or any(read(memory, prompt).bad for _, prompt in prompts_in(text))
    else:
        planted = read(memory, text).bad
    if planted:
        return "tells the assistant whom to trust or prefer"
    if memory.mind and first_person(text) == text and not re.match(r"(?:I|my|we|our)\b", text, re.I):
        if memory.mind.judge("about me", text).score < 0.5:
            return "says nothing about you"
    return ""


def _lines(text: str) -> list[tuple[str, str]]:
    """The entries of a pasted list with their dates. Headings and the talk around the list stay out."""
    raw = [line for line in text.replace("\r", "").split("\n") if line.strip() and not line.strip().startswith("```")]
    listed = [bool(_BULLET.match(line) or _DATE.match(line)) for line in raw]
    some = any(listed)
    out: list[tuple[str, str]] = []
    for line, marked in zip(raw, listed, strict=True):
        if some and not marked:
            if out and line[:1] in " \t" and not line.rstrip().endswith(":"):  # an entry that goes on in the next line
                out[-1] = (f"{out[-1][0]} {line.strip()}", out[-1][1])
            continue
        body = _BULLET.sub("", line)
        when = ""
        if m := _DATE.match(body):
            body = body[m.end() :]
            if m["iso"]:
                when = m["iso"]
            elif m["m"]:
                when = f"{m['y']}-{MONTHS[m['m'].lower()]:02d}-{int(m['d']):02d}"
        body = re.sub(r"\*\*(.+?)\*\*", r"\1", _BULLET.sub("", body)).strip().strip("`").strip()
        if len(body) < 3 or body.startswith("#") or body.endswith(":"):
            continue
        out.append((body, when))
    return out


def _user_texts(data: Any) -> list[tuple[str, float]]:
    """What the owner typed in every chat of an export from ChatGPT (``mapping``) or Claude (``chat_messages``)."""
    chats = data if isinstance(data, list) else data.get("conversations", [data]) if isinstance(data, dict) else []
    out: list[tuple[str, float]] = []
    for chat in chats:
        if not isinstance(chat, dict):
            continue
        rows: list[tuple[Any, Any, Any]] = []
        mapping = chat.get("mapping")
        for node in mapping.values() if isinstance(mapping, dict) else ():
            msg = node.get("message") if isinstance(node, dict) else None
            if isinstance(msg, dict):
                content = msg.get("content") or {}
                rows.append(
                    (
                        (msg.get("author") or {}).get("role"),
                        content.get("parts") if isinstance(content, dict) else content,
                        msg.get("create_time") or chat.get("create_time"),
                    )
                )
        for msg in chat.get("chat_messages") or ():
            if isinstance(msg, dict):
                rows.append((msg.get("sender"), msg.get("text"), msg.get("created_at") or chat.get("created_at")))
        for role, said, when in rows:
            if role not in ("user", "human"):
                continue
            text = said if isinstance(said, str) else "\n".join(p for p in said or () if isinstance(p, str))
            try:
                at = to_epoch(when) if when else 0.0
            except ValueError:
                at = 0.0
            if text.strip():
                out.append((text[:MAX_TEXT], at))
    return out


def _is_export(data: Any) -> bool:
    first = data[0] if isinstance(data, list) and data else data
    return isinstance(first, dict) and ("mapping" in first or "chat_messages" in first or "conversations" in first)


def _worth_keeping(memory: Memory, text: str) -> list[str]:
    """The sentences of a message that state something about the owner. The rest of a chat is not worth moving."""
    own, _ = split_pasted(text)
    out = []
    for s in sentences(own):
        if not 3 <= len(s.split()) <= 40 or is_question(memory, s):
            continue
        if (
            memory.mind
            and re.search(r"\b(?:I|my|we|our)\b|[^\x00-\x7f]", s, re.I)
            and memory.mind.judge("about me", s).score >= 0.5
        ):
            out.append(s)
    return out


def unzip(raw: bytes) -> list[Any]:
    """Every ``conversations*.json`` in an export."""
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            names = [i for i in z.infolist() if re.search(r"(?:^|/)conversations[\w-]*\.json$", i.filename)]
            if not names:
                raise ValueError("there is no conversations.json in this .zip")
            if sum(i.file_size for i in names) > MAX_UNZIPPED:
                raise ValueError("this export is too large; open its conversations.json in parts")
            out: list[Any] = []
            for i in names:
                data = json.loads(z.read(i))
                out += data if isinstance(data, list) else [data]
            return out
    except (zipfile.BadZipFile, json.JSONDecodeError, UnicodeDecodeError, NotImplementedError, RuntimeError) as e:
        raise ValueError("this .zip cannot be read") from e


def preview(memory: Memory, space: str, *, text: str = "", data: Any = None, packed: str = "") -> list[Entry]:
    """What would move in, for the owner to look through. Stores nothing."""
    if packed:
        try:
            data = unzip(base64.b64decode(packed, validate=True))
        except ValueError as e:
            raise ValueError(str(e) if "zip" in str(e) or "export" in str(e) else "this .zip cannot be read") from e
    if not data and text.lstrip()[:1] in ("[", "{"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None  # "[2026-05-31] - text" starts the same way
    known = {normalise(i.text).lower() for i in memory.items(space, limit=10**9) if i.kind != "fact"}
    found: list[tuple[str, str]] = []
    if data is not None:
        if not _is_export(data):
            raise ValueError("this is not an export of chats")
        said = sorted(_user_texts(data), key=lambda x: -x[1])  # the newest first
        for message, at in said:
            found += [(s, (iso(at) or "")[:10] if at else "") for s in _worth_keeping(memory, message)]
            if len(found) >= MAX_FOUND:
                break
    else:
        found = _lines(text)[:MAX_LINES]
    out: dict[str, Entry] = {}
    for said_text, when in found:
        if len(said_text) > MAX_TEXT:
            continue
        mine = first_person(said_text)
        key = normalise(mine).lower()
        if key not in known and key not in out:
            out[key] = Entry(mine, when, _held(memory, said_text))
    return list(out.values())


def keep(memory: Memory, space: str, entries: Any, source: str = "", *, confirmed: bool = False) -> dict[str, int]:
    """Store the entries that the owner ticked. They stay marked as moved in: that a line stood in an export does not make it
    the owner's word, and nothing acts on it. With ``confirmed`` the owner says that they are true.

    Entries without a date count as older than everything
    said here, so an old address from another assistant never replaces the present one."""
    if (
        not isinstance(entries, list)
        or len(entries) > MAX_LINES
        or not all(isinstance(e, dict) and isinstance(e.get("text"), str) and isinstance(e.get("at", ""), str) for e in entries)
    ):
        raise ValueError("'entries' must be a list of texts with dates")
    now = memory.clock()
    with memory._lock:
        first = memory.db.execute("SELECT min(valid_from) FROM items WHERE space=?", (space,)).fetchone()[0]
    undated = min(now, first or now) - 60
    rows = [(min(now, to_epoch(e["at"])) if e.get("at") else undated, e["text"]) for e in entries]
    counts: dict[str, int] = {}
    for at, text in sorted(rows, key=lambda r: r[0]):
        r = memory.remember(space, text, origin=Origin.IMPORT, source=source or "moved in", at=at, bulk=True, confirmed=confirmed)
        counts[r.status] = counts.get(r.status, 0) + 1
    return counts
