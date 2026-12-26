"""Gives the code English wording to work with, whatever language or phrasing the user and the website use.

The rules that decide what a button does and what a list shows are written for English. Instead of
rules for each language, a model says what short texts mean, and the same rules then read that.
The model that translates sees a list of short texts and nothing else. Its answer never allows
anything on its own: the driver keeps using the page's real controls, the approval card shows the
page's own words, and text that the rules understand already is never replaced.
"""

from __future__ import annotations

import asyncio
import re
import unicodedata
from typing import Awaitable, Callable

from .models import Element, Observation, Table
from .request import SIGN_IN, SIGN_UP, take_login
from .sanitizer import QUARANTINE_AT, REDACTED, Sanitizer, detect, fold, render
from .tasks import action_class, loose, meaning_known, plan

Ask = Callable[[list[str]], Awaitable[list[str]]]
AT_ONCE = 40
MOST = 240  # new texts on one page
LONGEST = 160
_FUNCTION_WORDS = set("the and to of in for your is with on or from this my you by at are all no not we our a an it be".split())


def _letters(text: str) -> list[str]:
    return [c for c in text if c.isalpha()]


def other_script(text: str) -> bool:
    """Is a good part of this written in letters that English does not have?"""
    letters = _letters(text)
    return bool(letters) and sum("LATIN" not in unicodedata.name(c, "") for c in letters) >= 0.2 * len(letters)


def foreign(obs: Observation) -> bool:
    """Is this page probably not in English? A wrong yes costs one model call, a wrong no leaves things as they were."""
    if obs.lang and not obs.lang.lower().startswith("en"):
        return True
    text = " ".join([obs.title, *(e.name for e in obs.elements), *obs.text_blocks, *(c for t in obs.tables for r in t.rows for c in r)])
    if other_script(text):
        return True
    spoken = re.findall(r"[^\W\d_]+", text.lower())
    return len(spoken) >= 80 and not _FUNCTION_WORDS & set(spoken)


def believable(text: str, english: str) -> bool:
    """A translation is short, on one line, and holds no figures of its own."""
    figures = lambda t: set(re.findall(r"\d+", unicodedata.normalize("NFKC", t)))  # noqa: E731
    plain = "".join(str(unicodedata.digit(c)) if c.isdigit() else c for c in text)
    return bool(english.strip()) and "\n" not in english and len(english) <= 4 * len(text) + 40 and figures(english) <= figures(plain) and REDACTED not in english


class Interpreter:
    def __init__(self, ask: Ask | None):
        self.ask = ask
        self.known: dict[str, str] = {}
        self.failed = False

    async def learn(self, texts: list[str]) -> bool:
        """Ask what these mean. False when some could not be asked about."""
        todo = [t for t in dict.fromkeys(texts) if t not in self.known and len(_letters(t)) > 1 and len(t) <= LONGEST and REDACTED not in t]
        if self.ask is None:
            return not todo
        ask = todo[:MOST]
        parts = [ask[i : i + AT_ONCE] for i in range(0, len(ask), AT_ONCE)]
        good = len(ask) == len(todo)
        for part, answer in zip(parts, await asyncio.gather(*(self.ask(p) for p in parts), return_exceptions=True)):
            if isinstance(answer, BaseException):
                good = False
                continue
            self.known.update((t, e.strip() if believable(t, e) else t) for t, e in zip(part, answer))
        return good

    def english(self, text: str) -> str:
        """The usual English wording. Text that the rules read already stays as it is."""
        return text if meaning_known(text) else self.known.get(text, text)

    async def run(self, obs: Observation) -> Observation:
        """The page with its wording in English, for the code and the planner. `shown` keeps what a control really says."""
        if self.ask is None:
            return obs
        cells = [c for t in obs.tables for row in t.rows for c in row]
        if foreign(obs):
            names = [n for e in obs.elements for n in (e.name, e.item, *e.scope.split(" | "))]
            heads = [h for t in obs.tables for h in (t.title, *t.headers)]
            asked = [obs.title, *heads, *names, *cells, *obs.text_blocks]
        else:  # an English button that uses its own words, such as "Grab it"
            asked = [e.name for e in obs.elements if e.role == "button" and e.submits == "post" and e.state == "visible" and len(e.name.split()) <= 5]
        asked = [t for t in asked if not meaning_known(t)]
        good = await self.learn(asked)
        found = {t: self.known[t] for t in asked if t in self.known and fold(self.known[t]) != fold(t)}
        if not found:
            return obs if good else obs.model_copy(update={"untranslated": True})
        flags = sorted({f"{kind}:translated" for e in found.values() for kind in detect(e)})
        controls = {e.name for e in obs.elements if e.role in ("button", "link") and action_class(self.english(e.name))}
        data = set(cells) - controls

        def label(text: str) -> str:
            english = self.english(text)
            return REDACTED if english != text and detect(english) else english

        def both(text: str) -> str:
            """Names of things keep the site's own words, so that the user recognises them."""
            english = label(text)
            return english if english in (text, REDACTED) or text in controls else f"{text} ({english})"

        def either(text: str) -> str:
            return both(text) if text in data else label(text)

        def element(e: Element) -> Element:
            name = either(e.name)
            return e.model_copy(update={"name": name, "shown": e.name if name != e.name else "", "item": either(e.item), "scope": " | ".join(either(p) for p in e.scope.split(" | "))})

        risk = max(obs.risk_score, 0.7) if flags else obs.risk_score
        new = obs.model_copy(update={
            "title": label(obs.title), "elements": [element(e) for e in obs.elements], "text_blocks": [both(t) for t in obs.text_blocks],
            "tables": [Table(title=label(t.title), headers=[label(h) for h in t.headers], rows=[[both(c) for c in row] for row in t.rows]) for t in obs.tables],
            "injection_flags": sorted({*obs.injection_flags, *flags}), "risk_score": risk, "quarantined": risk >= QUARANTINE_AT, "untranslated": not good,
        })
        new.prompt_safe_view = render(new)
        return new


class Reader:
    """What every page goes through before code or planner sees it: cleaned first, then put into English."""

    def __init__(self, sanitizer: Sanitizer, interpreter: Interpreter):
        self.sanitizer, self.interpreter = sanitizer, interpreter

    async def run(self, obs: Observation) -> Observation:
        return await self.interpreter.run(await self.sanitizer.run(obs))


# ---------------------------------------------------------------- the request

# Exact text that must come through unchanged, so the model never handles it: quotes, addresses of people, long numbers, secrets.
EXACT = re.compile(r"\"[^\"]+\"|“[^”]+”|«[^»]+»|„[^“”]+[“”]|\[kept private\]|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|https?://\S+|\+?\d[\d -]{5,}\d")


def unclear(request: str) -> bool:
    """Do the rules read this request only partly?"""
    if other_script(request):
        return True
    goal = plan(request)
    return goal is not None and any(not t.known or loose(t) for t in goal.tasks)


async def understood(planner: object, request: str) -> str:
    """The request in plain English commands, or "" when the rules understand it already. The password is taken out first."""
    restate = getattr(planner, "restate", None)
    clean, login = take_login(request.strip(), keep_name=True)  # a name is hidden below, where it can be put back
    if restate is None or not clean or not unclear(clean):
        return ""
    kept: list[str] = []

    def hide(m: re.Match) -> str:
        kept.append(m[0])
        return f"[{len(kept)}]"

    try:
        said = " ".join((await restate(EXACT.sub(hide, clean))).split())
    except Exception:  # without it the request is read as before
        return ""
    if len(said) > 4 * len(clean) + 80 or {int(n) for n in re.findall(r"\[(\d+)\]", said)} != set(range(1, len(kept) + 1)):
        return ""
    plain = "".join(str(unicodedata.digit(c)) if c.isdigit() else c for c in clean)
    if any(int(n) > 12 and n not in re.findall(r"\d+", plain) for n in re.findall(r"\d+", re.sub(r"\[\d+\]", "", said))):
        return ""  # a figure that the user did not give
    said = re.sub(r"\[(\d+)\]", lambda m: re.sub(r"^[„«“](.*)[“”»]$", r'"\1"', kept[int(m[1]) - 1]), said)
    if login and login[0] and not any(SIGN_UP.match(p) for p in said.split(", then ")):
        said = said.replace(login[0], "[kept private]")  # only the form for a new account needs it
    return said if plan(said) is None or SIGN_UP.match(said) or SIGN_IN.match(said) or all(t.known for t in plan(said).tasks) else ""  # type: ignore[union-attr]
