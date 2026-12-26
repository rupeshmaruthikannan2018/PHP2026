"""Turns what the user says into work: on which website, in which order, and how it goes on from the last answer.

"Open flipkart and find the cheapest kettle", "compare the price on shop-a.com and shop-b.com", and, after an
answer, "the second one, size M". A model reads this from the user's own words. It sees no text of any page:
entries of the last answer are only numbered marks to it. What it returns is checked here, and every change is
still approved on its own card later.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from .language import EXACT
from .request import take_login
from .sanitizer import detect
from .tasks import plan

MOST_SITES = 4


@dataclass
class Leg:
    url: str  # "" for the page that is open
    request: str  # "" when the website is only to be opened
    named: bool = True  # did the user name this website?
    typed: bool = False  # with its whole address?

    @property
    def changes(self) -> bool:
        goal = plan(self.request) if self.request else None
        return goal is None and bool(self.request) or goal is not None and any(t.kind != "read" for t in goal.tasks)

    @property
    def needs_yes(self) -> bool:
        """Opening a page is harmless. Orders and passwords at a website that the model picked are not."""
        return bool(self.url) and (not self.named and self.changes or not self.typed and take_login(self.request)[1] is not None)


@dataclass
class Route:
    say: str = ""
    legs: list[Leg] = field(default_factory=list)


@dataclass
class Talk:
    """What the user said since the last new task, and what came of it."""

    said: list[str] = field(default_factory=list)
    done: list[str] = field(default_factory=list)  # parts of it that are finished, in the user's words
    listed: list[str] = field(default_factory=list)  # names of the entries in the last answer


def bare(host: str) -> str:
    return host.lower().removeprefix("www.")


def _name(host: str) -> str:
    """The part of an address that people call a website by: amazon for www.amazon.co.in."""
    return max(bare(host).split(".")[:-1] or [host], key=len)


def _same(a: str, b: str) -> bool:
    a, b = bare(a), bare(b)
    return a == b or a.endswith("." + b) or b.endswith("." + a)


def address(site: str, words: str) -> tuple[str, bool, bool]:
    """(address, was it named, was it typed in full) for a website that the model gives."""
    site = site.strip().rstrip("/")
    u = urlsplit(site if re.match(r"(?i)https?://", site) else f"https://{site}")
    try:
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return "", False, False
    local = host == "localhost" or bool(re.fullmatch(r"\d+(?:\.\d+){3}", host))
    if u.username or u.password or not (local or re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]", host)):
        return "", False, False
    low = words.lower()
    typed = bool(re.search(rf"(?<![\w.-]){re.escape(bare(host))}(?![\w-]|\.\w)", low.replace("www.", "")))
    if local:
        if not typed or port and f":{port}" not in low:
            return "", False, False  # nothing on the user's own network is opened on a guess
        return f"{u.scheme if '://' in site else 'http'}://{u.netloc}{u.path}", True, True
    squeezed = re.sub(r"[\s'’.-]+", "", low)
    named = typed or len(_name(host)) > 2 and _name(host).replace("-", "") in squeezed
    path = u.path + (f"?{u.query}" if u.query else "")
    path = path if typed and path in words else ""  # deep links only when the user gave them
    return f"https://{u.netloc}{path}", named, typed


def typed_address(words: str) -> str:
    """The one website that the user wrote out, for when no model can be asked."""
    plain = re.sub(r"\S+@\S+", " ", words)
    found = {address(m, words)[0] for m in re.findall(r"(?i)(?:https?://)?(?:www\.)?(?:[a-z0-9-]+\.)+[a-z]{2,}(?![\w@])(?:/\S*)?", plain)} - {""}
    return found.pop() if len(found) == 1 else ""


def origin_differs(url: str, here: str) -> bool:
    return bool(url) and not (here and _same(urlsplit(url).hostname or "", urlsplit(here).hostname or ""))


def _figures(text: str) -> set[str]:
    return set(re.findall(r"\d+", "".join(str(unicodedata.digit(c)) if c.isdigit() else c for c in unicodedata.normalize("NFKC", text))))


async def route(planner: object, talk: Talk, here: str, region: str = "") -> Route | None:
    """None when no model could say, or when its answer does not hold up."""
    ask = getattr(planner, "route", None)
    if ask is None or not talk.said:
        return None
    kept: list[str] = []

    def shown(text: str) -> str:
        """Exact texts and logins stay here. The model gets marks."""
        clean, login = take_login(text)
        if login is None:  # a password without a user name is of no use, so nobody gets it
            text = clean
        secrets = {"\ue010": login[1], "\ue011": login[0]} if login else {}
        for mark, secret in secrets.items():
            text = text.replace(secret, mark) if secret else text

        def hide(m: re.Match) -> str:
            kept.append("".join(secrets.get(c, c) for c in m[0]))
            return f"[{len(kept)}]"

        return re.sub(rf"{EXACT.pattern}|[\ue010\ue011]", hide, text)

    earlier = [shown(t) for t in talk.said[:-1]]
    done = [shown(t) for t in talk.done]
    now = shown(talk.said[-1])
    host = urlsplit(here).netloc
    lines = [f"WEBSITE THAT IS OPEN: {host or 'none'}"]
    if re.fullmatch(r"[\w/+-]{2,40}", region):
        lines.append(f"TIME ZONE OF THE USER: {region}")
    if earlier:
        lines += ["EARLIER MESSAGES:", *(f"- {t}" for t in earlier), "FINISHED ALREADY:", *([f"- {t}" for t in done] or ["- nothing"])]
        if talk.listed:
            lines.append(f"THE LAST ANSWER LISTED {len(talk.listed)} ENTRIES, in this order: " + " ".join(f"{{{i}}}" for i in range(1, len(talk.listed) + 1)))
    lines.append(f"NEW MESSAGE: {now}")
    try:
        got = await ask("\n".join(lines))
    except Exception:  # the request is then read as it stands, on the page that is open
        return None

    def back(text: str) -> str | None:
        marks = [int(n) for n in re.findall(r"\[(\d+)\]", text)]
        entries = [int(n) for n in re.findall(r"\{(\d+)\}", text)]
        if any(not 0 < n <= len(kept) for n in marks) or any(not 0 < n <= len(talk.listed) for n in entries):
            return None
        plain = re.sub(r"\[\d+\]|\{\d+\}", "", text)
        if any(int(n) > 12 for n in _figures(plain) - _figures(" ".join([*earlier, now]))):
            return None  # a figure that the user did not give
        text = re.sub(r"\[(\d+)\]", lambda m: kept[int(m[1]) - 1], text)
        return re.sub(r"\{(\d+)\}", lambda m: '"' + re.sub(r'["“”\s]+', " ", talk.listed[int(m[1]) - 1]).strip() + '"', text)

    words = " ".join(talk.said)
    legs: list[Leg] = []
    steps = got.get("steps")
    for s in steps if isinstance(steps, list) else []:
        if not isinstance(s, dict):
            return None
        site, do = back(str(s.get("site") or "").strip()), back(" ".join(str(s.get("do") or "").split()))
        if site is None or do is None or len(do) > 1000 or detect(do):
            return None
        url, named, typed = address(site, words) if site else ("", True, False)
        if site and not url:
            return Route(say="Which website should I use? Tell me its address, such as shop.example.com.")
        at = urlsplit(url).hostname or ""
        if url and host and (_same(at, urlsplit(here).hostname or "") and urlsplit(url).path in ("", "/") or not typed and _name(at) == _name(urlsplit(here).hostname or "")):
            url = ""
        if not url and not here and not legs:
            return Route(say="Which website should I use? Tell me its name or address.")
        if url or do:
            legs.append(Leg(url, do, named, typed))
    say = str(got.get("say") or "").strip()[:800]
    if not legs:
        return Route(say=say) if say else None
    if len(legs) == 1 and len(talk.said) == 1 and not legs[0].url:
        legs[0].request = talk.said[0]  # the user's own words are better than anybody's version of them
    return Route(legs=legs[:MOST_SITES])
