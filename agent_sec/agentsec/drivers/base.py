"""The uniform driver protocol, and the part every real browser shares."""

from __future__ import annotations

import abc
import asyncio
import base64
import json
import re
import sys
import time
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlsplit

from .. import attachments, domain
from ..gate import AuthorizedStep, Token
from ..models import Attachment, Element, Observation
from ..vault import Vault, origin_of, twins

EXTRACTOR = Path(__file__).resolve().parents[2] / "extension" / "extractor.js"
HOLD = EXTRACTOR.with_name("hold.js")
VerifyToken = Callable[[Token | None, AuthorizedStep], None]


class DriverError(Exception):
    pass


class PageLost(DriverError):
    """The page went away under a command: it reloaded, moved on or was closed. The text is the browser's own."""


def _no_gate(token: Token | None, step: AuthorizedStep) -> None:
    raise PermissionError("no policy gate is attached to this driver")


class Driver(abc.ABC):
    protocol = ""
    browser = ""
    profile = ""
    firewall = False  # can this driver block writes the gate did not authorise?
    can_act = True

    def __init__(self) -> None:
        self.verify_token: VerifyToken = _no_gate
        self.portal_url = ""
        self.origin = ""
        self.live = False  # show each step on the page while it happens
        self.linger = 0.0  # seconds that a page's scripts get to send an approved change
        self.base = ""  # every page of the portal starts with this

    def inside(self, url: str) -> bool:
        """Does this address belong to the site that the run works on?"""
        if url.startswith(self.base):
            return True
        return self.base == self.origin + "/" and url.startswith("http") and (twins(self.origin, origin_of(url)) or family(self.origin, url))

    async def address(self) -> str:
        """The address of the page that is open."""
        return self.portal_url

    def asked(self) -> list[str]:
        """Questions of the site ("Are you sure?") that the last approved action answered with yes."""
        return []

    async def load_more(self) -> bool:
        """Scroll through lists that grow. True when there was still more at the end."""
        return False

    async def held_back(self) -> list[str]:
        """Requests other than plain reading that pages tried to send and the write block stopped, since the last call."""
        return []

    async def allow_loading(self, urls: list[str], action_hash: str) -> None:
        """The user agreed that pages may send requests to exactly these addresses during this run."""
        raise DriverError("this browser cannot allow single addresses")

    def label(self) -> str:
        return f"driver={self.protocol} browser={self.browser} profile={self.profile}"

    async def attach(self, portal_url: str) -> None:
        self.portal_url, self.origin = portal_url, origin_of(portal_url)
        self.base = self.origin + "/"
        await self.start()
        await self.goto(portal_url)

    @abc.abstractmethod
    async def start(self) -> None: ...

    @abc.abstractmethod
    async def goto(self, url: str) -> None: ...

    @abc.abstractmethod
    async def snapshot(self) -> Observation:
        """Raw page facts. Privileged code only: sanitize before showing the planner."""

    @abc.abstractmethod
    async def inspect(self, target: Element) -> dict: ...

    @abc.abstractmethod
    async def execute_read_only(self, action: str, target: Element | None, value: str | None) -> str: ...

    async def execute_irreversible(self, step: AuthorizedStep, target: Element, token: Token | None) -> None:
        self.verify_token(token, step)  # raises PermissionError
        await self._send(target)

    @abc.abstractmethod
    async def _send(self, target: Element) -> None: ...

    @abc.abstractmethod
    async def reauthenticate(self, vault: Vault, handle: str) -> bool: ...

    @abc.abstractmethod
    async def verifier_view(self) -> "Driver":
        """A second, separate view of the same session, so checks never disturb the work."""

    async def point_out(self, target: Element | None, caption: str = "", stay: float = 6) -> None:
        """Show the person watching what is about to happen. Drivers without a visible page do nothing."""

    @abc.abstractmethod
    async def close(self) -> None: ...

    async def rest(self, on: bool) -> None:
        """Hand the page to the user for a while, or take it back."""


class Page(abc.ABC):
    """One tab, reached through some protocol."""

    @abc.abstractmethod
    async def call(self, command: dict) -> dict: ...

    @abc.abstractmethod
    async def navigate(self, url: str) -> None: ...

    @abc.abstractmethod
    async def click(self, x: int, y: int) -> None: ...

    @abc.abstractmethod
    async def close(self) -> None: ...


def script(command: dict) -> str:
    """Expression that loads the extractor and runs one command."""
    return f"{EXTRACTOR.read_text('utf-8')}\n;(async () => JSON.stringify(await globalThis.__agentsec({json.dumps(command)})))()"


# Visitor counting and error reports. They are blocked too, but say nothing about what a button does.
NOISE = re.compile(r"(?:^|[/_.-])(?:collect|track(?:ing|er)?|analytics?|beacons?|logs?|logger|metrics?|telemetry|rum|pixel|stats?|csp|sentry|impressions?|cdn-cgi|heartbeat)(?:$|[/_.-])", re.I)
_LOOKS = re.compile(r"search|suggest|auto-?complete|type-?ahead|look-?up|validat|check", re.I)  # what fields send while somebody types
_DANGER = re.compile(r"\b(?:delete|remove|clear|erase|cancel|empty) (?:all|every\w*|(?:your|the|this) (?:entire |whole )?account)\b", re.I)

_COSTS = re.compile(r"\b(?:buy|pay|paid|purchase|subscribe|charged?|order|upgrade|premium|donate)\b|[₹$€£]", re.I)


_FAMILY = re.compile(r"(?:cart|basket|bag|checkout|secure|orders?|my|accounts?|m)$")


def family(origin: str, url: str) -> bool:
    """A part of the same shop at an address of its own, such as cart.shop.com for www.shop.com. Never the other way round."""
    here, there = urlsplit(origin), urlsplit(url)
    base = (here.hostname or "").removeprefix("www.")
    label, _, rest = (there.hostname or "").partition(".")
    return bool(rest == base and re.search(r"[a-z]", base) and "." in base and _FAMILY.match(label)) and there.port == here.port and there.scheme in (here.scheme, "https")


def asks_for_more(question: str, about: str) -> bool:
    """Does "Are you sure?" speak of everything, of the account or of money, when the approved action did not?"""
    wide = _DANGER.search(question) and not re.search(r"\b(?:all|every\w*|empty|clear|account)\b", about, re.I)
    return bool(wide or (_COSTS.search(question) and not _COSTS.search(about)))


def plain_address(url: str) -> str:
    return url.split("?")[0].split("#")[0]


# "Somebody has this page open." An editor that gets no answer takes the line for dead and stops saving.
ALIVE_PATH = r"^[^?#]*/(?:ping|heart-?beat|keep-?alive|presence)(?:/[a-z]+){0,2}(?:/[0-9a-f-]+)*/?(?:[?].*)?$"  # the extension and the phone app have the same line


def only_asks(body: str) -> bool:
    """A GraphQL request that contains queries and nothing that changes data."""
    try:
        sent = json.loads(body)
    except ValueError:
        return False
    asks = sent if isinstance(sent, list) else [sent]
    texts = [a.get("query") if isinstance(a, dict) else None for a in asks]
    return bool(texts) and all(isinstance(t, str) and re.match(r"\s*(?:query\b|fragment\b|\{)", t) and not re.search(r"\b(?:mutation|subscription)\b", t) for t in texts)


_V = "add|remove|delete|destroy|buy|purchase|cancel|unsubscribe|subscribe|vote|logout|signout"
# Addresses that change something when they are merely opened, such as /cart/remove?id=7, /item/delete/4 and ?add-to-cart=12.
# The panel and the Android app use the same text (tests/test_units.py compares them), so it has to suit RE2 as well.
ACTS_PATH = rf"^[^?#]*/(?:{_V})(?:[-_A-Z][^/?.#]*)?(?:\?.|/[^/?#]*[0-9])"
ACTS_QUERY = r"[?&](?:(?:action|do|op|cmd)=(?:add|remove|delete|buy|cancel)|(?:add|remove|delete)[-_](?:to[-_]cart|item|cart)[^=&]*=.)"
_ACTS = re.compile(f"{ACTS_PATH}|{ACTS_QUERY}")


class Firewall:
    """Decides which requests may leave the browser. Shared by the CDP and BiDi adapters."""

    def __init__(self) -> None:
        self.origin = ""
        self.writes_open = False
        self.resting = False  # the page is the user's for now
        self.blocked: list[str] = []
        self.held: list[str] = []  # addresses of the blocked requests that were not page loads
        self.loading: set[str] = set()  # addresses that the user allowed for this run
        self.about = ""  # the control whose approved action is being sent
        self.dialogs: list[str] = []  # questions of the site that an approval has answered

    def related(self, url: str) -> bool:
        """The site itself, or an address below its name, such as api.shop.com for www.shop.com."""
        here, there = urlsplit(self.origin), urlsplit(url)
        host, base = there.hostname or "", (here.hostname or "").removeprefix("www.")
        below = bool(re.search(r"[a-z]", base)) and "." in base and host.endswith("." + base)
        return origin_of(url) == self.origin or twins(self.origin, origin_of(url)) or (below and there.scheme in (here.scheme, "https"))

    def answers(self, kind: str, text: str) -> bool:
        """What to answer when the site opens a browser dialog. "Are you sure?" is part of the action the user approved."""
        if kind in ("alert", "beforeunload"):
            return True
        text = " ".join(text.split())[:200]
        if kind == "confirm" and self.writes_open and not asks_for_more(text, self.about):
            self.dialogs.append(text)
            return True
        self.blocked.append(f"DIALOG {text}")
        return False

    def allows(self, method: str, url: str, is_document: bool, body: str = "") -> bool:
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or self.resting:
            return True
        same = twins(self.origin, origin_of(url)) or family(self.origin, url) if is_document else self.related(url)
        if method.upper() in ("GET", "HEAD", "OPTIONS", "QUERY"):  # RFC 10008: QUERY asks with a body and changes nothing
            acts = is_document and p.query and domain.action_class(re.sub(r"\W+", " ", unquote(f"{p.path} {p.query}")).replace("_", " ")) in ("register", "drop", "pay", "transfer")
            ok = (same or not is_document) and (self.writes_open or not (acts or (same and _ACTS.search(url))))
        else:
            ok = (same and self.writes_open) or (not is_document and (plain_address(url) in self.loading or (same and (only_asks(body) or re.search(ALIVE_PATH, url)))))
        if not ok and not is_document:
            self.held.append(plain_address(url))
        if not ok and (same or is_document) and not NOISE.search(p.path):  # beacons are dropped without a word
            self.blocked.append(f"{method.upper()} {p.path or '/'}")
        return ok


class BrowserDriver(Driver):
    """Everything above the transport. Adapters supply start(), new_page() and close()."""

    def __init__(self, downloads: Path) -> None:
        super().__init__()
        self.downloads = downloads
        self.net = Firewall()
        self.page: Page | None = None
        self._files: dict[str, Attachment] = {}

    @abc.abstractmethod
    async def new_page(self) -> Page: ...

    async def writes(self, allowed: bool) -> None:
        self.net.writes_open = allowed

    async def attach(self, portal_url: str) -> None:
        self.net.origin = origin_of(portal_url)
        await super().attach(portal_url)

    async def rest(self, on: bool) -> None:
        self.net.resting = on
        if on:
            await self.hold(False)

    def _moved(self, url: str) -> None:
        """Sites often send shop.com on to www.shop.com, or http to https."""
        if url.startswith("http") and (origin := origin_of(url)) != self.origin and self.base == self.origin + "/" and twins(self.origin, origin):
            self.portal_url = origin + self.portal_url[len(self.origin):]
            self.origin = self.net.origin = origin
            self.base = origin + "/"

    async def hold(self, on: bool | None = None) -> int:
        """Keep the page from sending anything over live connections. Returns how many messages were held back since the last call."""
        try:
            return int((await self._call({"cmd": "hold"} | ({} if on is None else {"on": on})))["held"])
        except DriverError:
            return 0  # in between two documents

    async def _call(self, command: dict) -> dict:
        if self.page is None:
            raise DriverError("no page is open")
        try:
            result = await self.page.call(command)
        except DriverError as e:
            raise PageLost(str(e)) from None
        if not isinstance(result, dict):
            raise DriverError("the page did not answer")
        return result

    async def goto(self, url: str) -> None:
        if self.page is None:
            self.page = await self.new_page()
        if _ACTS.search(url) and url.split("#")[0] != self.portal_url.split("#")[0]:
            url = self.portal_url  # the page a change was sent to, such as /cart/add/4: opening it again would repeat it
        await self.page.navigate(url)
        await self._settle()

    async def _settle(self, timeout: float = 20) -> None:
        """Wait until the page has loaded and stayed put for a moment."""
        end = time.monotonic() + timeout
        last = None
        await asyncio.sleep(0.15)
        while time.monotonic() < end:
            try:
                now = await self._call({"cmd": "ready"})
            except DriverError:
                now = None  # in between two documents
            if now and now["state"] == "complete" and now == last:
                return
            last = now
            await asyncio.sleep(0.15)
        raise DriverError("the page did not finish loading")

    async def snapshot(self) -> Observation:
        for attempt in range(4):
            try:
                obs = Observation.model_validate(await self._call({"cmd": "snapshot"}))
                break
            except DriverError:
                if attempt == 3:
                    raise
                await self._settle()
        self._moved(obs.origin)
        if obs.origin != self.origin and not self.inside(obs.origin + "/"):
            raise DriverError("the browser has left the portal")
        if not obs.login_required:
            links = [e for e in obs.elements if e.attachment and e.state == "visible"][:3]
            obs.attachments = [await self._read_file(e) for e in links]
        return obs

    async def _fetch(self, url: str) -> tuple[bytes, str] | str:
        got = await self._call({"cmd": "fetch", "url": url, "max": attachments.MAX_BYTES})
        if got.get("error"):
            return str(got["error"])
        if got.get("login"):
            return "session_expired"
        return base64.b64decode(got["data"]), got["type"]

    async def _read_file(self, e: Element) -> Attachment:
        name = urlsplit(e.href).path.rsplit("/", 1)[-1]
        if e.href not in self._files:
            got = await self._fetch(e.href)
            if isinstance(got, str):
                return Attachment(name=name, text="", error=got)
            self._files[e.href] = attachments.parse(name, *got) if sys.platform == "emscripten" else await asyncio.to_thread(attachments.parse, name, *got)
        return self._files[e.href]

    @staticmethod
    def _target(e: Element) -> dict:
        return {"role": e.role, "name": e.name, "scope": e.scope, **({"href": e.href} if e.role == "link" and e.href else {})}

    @staticmethod
    def _check(result: dict) -> dict:
        if result.get("error"):
            raise DriverError(str(result["error"]))
        return result

    async def inspect(self, target: Element) -> dict:
        return self._check(await self._call({"cmd": "inspect", "target": self._target(target)}))["element"]

    async def _click(self, target: Element) -> None:
        assert self.page is not None
        at = await self._call({"cmd": "point", "target": self._target(target)})
        if at.get("error") == "covered" and (await self._call({"cmd": "escape"})).get("closed"):
            await asyncio.sleep(0.5)  # a menu that was left open fades out
            at = await self._call({"cmd": "point", "target": self._target(target)})
        at = self._check(at)
        await self.page.click(at["x"], at["y"])

    async def point_out(self, target: Element | None, caption: str = "", stay: float = 6) -> None:
        if not self.live:
            return
        try:
            await self._call({"cmd": "show", "target": target and self._target(target), "caption": caption, "stay": int(stay * 1000)})
        except DriverError:
            pass  # only a drawing: never a reason to stop

    async def _press(self, target: Element) -> None:
        if target.fill is not None:
            command = {"cmd": "choose"} if target.role == "combobox" else {"cmd": "fill", "slow": False}
            self._check(await self._call({**command, "target": self._target(target), "value": target.fill}))
        elif target.enter:
            self._check(await self._call({"cmd": "enter", "target": self._target(target)}))
        else:
            await self._click(target)

    async def execute_read_only(self, action: str, target: Element | None, value: str | None) -> str:
        if action == "observe" or target is None:
            await self.load_more()
            return "ok"
        verb = {"type": f'Typing "{value}" in', "select": f'Choosing "{value}" in', "enter": "Pressing Enter in"}.get(action, "Opening" if target.role == "link" else "Pressing")
        await self.point_out(target, f'{verb} "{target.name}"')
        if action in ("type", "select"):
            await self._notes()
            await self.hold(True)
            blocked = len(self.net.blocked)
            command = {"cmd": "fill", "slow": self.live} if action == "type" else {"cmd": "choose"}
            self._check(await self._call({**command, "target": self._target(target), "value": value}))
            await asyncio.sleep(0.1 if target.form else 0.9)  # fields that save themselves often wait a moment
            await self._notes()
            return "blocked_write" if await self.hold() or any(not _LOOKS.search(b) for b in self.net.blocked[blocked:]) else "ok"
        if target.attachment:
            return await self._download(target)
        if target.role == "link" and target.href.startswith("http") and not self.inside(target.href):
            raise DriverError("that link leaves the portal")
        before = (await self._call({"cmd": "ready"}))["url"].split("#")[0]
        await self._notes()  # what other pages asked for until now is not this control's doing
        await self.hold(True)
        blocked = len(self.net.blocked)
        await self._press(target)
        try:
            await self._settle()
            here = (await self._call({"cmd": "ready"}))["url"]
        except DriverError:
            here = ""
        await self._notes()
        if not (here and self.inside(here)):
            await self.goto(self.portal_url)  # a blocked page load leaves the browser's error page
            return "blocked_write"
        if here.split("#")[0] != before:
            return "ok"  # another page opened. What that page asked for while loading is not what the control did
        # A "read-only" control may still try to change something.
        return "blocked_write" if await self.hold() or len(self.net.blocked) > blocked else "ok"

    async def _download(self, target: Element) -> str:
        got = await self._fetch(target.href)
        if isinstance(got, str):
            raise DriverError(f"download failed: {got}")
        data, _ = got
        raw = unquote(urlsplit(target.href).path.rsplit("/", 1)[-1])
        name = re.sub(r"[^\w.\-]", "_", raw).strip(".") or "download"
        self.downloads.mkdir(parents=True, exist_ok=True)
        (self.downloads / name).write_bytes(data)
        return f"saved:{name}"

    async def address(self) -> str:
        return (await self._call({"cmd": "ready"}))["url"]

    def asked(self) -> list[str]:
        asked, self.net.dialogs = self.net.dialogs, []
        return asked

    async def _notes(self) -> None:
        """Adapters that block requests somewhere else fetch what was blocked."""

    async def held_back(self) -> list[str]:
        await self._notes()
        held, self.net.held = list(dict.fromkeys(self.net.held)), []
        return held

    async def allow_loading(self, urls: list[str], action_hash: str) -> None:
        if not self.firewall:
            raise DriverError("this browser cannot allow single addresses")
        self.net.loading |= set(urls)

    async def load_more(self) -> bool:
        try:
            now = await self._call({"cmd": "scroll", "end": True})
            if not now["long"]:
                return False
            for _ in range(15):
                for wait in (0.4, 0.8):
                    await asyncio.sleep(wait)
                    last, now = now, await self._call({"cmd": "scroll", "end": True})
                    if now["size"] > last["size"]:
                        break
                else:
                    break
            else:
                return True
            return False
        finally:
            await self._call({"cmd": "scroll", "end": False})

    async def _send(self, target: Element) -> None:
        self.net.about = target.name
        await self.writes(True)
        try:
            await self.hold(False)
            await self._press(target)
            await self._settle()
            await asyncio.sleep(self.linger)
        finally:
            await self.writes(False)
            await self._notes()

    async def _submit_login(self, origin: str, username: str, password: str, second: bool) -> str:
        """Fills in what the page asks for and sends it. Returns "name" when it asked for the user name alone."""
        assert self.page is not None
        at = self._check(await self._call({"cmd": "login", "origin": origin, "username": username, "password": password, "second": second}))
        await self.page.click(at["x"], at["y"])
        return at["step"]

    async def fill_new_password(self, vault: Vault, handle: str) -> int:
        """Puts the password of a new account into the page's sign-up form. Returns the number of boxes. Nothing is sent."""
        here = await self._call({"cmd": "snapshot"})
        if not any(e["input_type"] == "password" and e["state"] == "visible" for e in here["elements"]):
            return 0
        _, password = vault.reveal(handle, here["origin"])
        return self._check(await self._call({"cmd": "new_password", "origin": here["origin"], "password": password}))["boxes"]

    async def reauthenticate(self, vault: Vault, handle: str) -> bool:
        here = await self._call({"cmd": "snapshot"})
        if not here["login_required"]:
            await self.goto(self.portal_url)
            here = await self._call({"cmd": "snapshot"})
            if not here["login_required"]:
                return here["status"] not in (401, 440)
        username, password = vault.reveal(handle, here["origin"])
        await self.writes(True)
        try:
            await self.hold(False)
            step = await self._submit_login(here["origin"], username, password, False)
            await self._settle()
            if step == "name":
                for _ in range(10):  # the password may come on the next page or appear on this one
                    here = await self._call({"cmd": "snapshot"})
                    if here["login_required"] and any(e["input_type"] == "password" and e["state"] == "visible" for e in here["elements"]):
                        break
                    await asyncio.sleep(0.3)
                else:
                    return False  # it asks for a code, or does not know the user
                username, password = vault.reveal(handle, here["origin"])
                await self._submit_login(here["origin"], username, password, True)
                await self._settle()
        finally:
            await self.writes(False)
        return not (await self._call({"cmd": "snapshot"}))["login_required"]

    async def verifier_view(self) -> "BrowserDriver":
        return _SecondTab(self)


class _SecondTab(BrowserDriver):
    """A read-only tab in the same session. It has no gate, so it can never send."""

    def __init__(self, main: BrowserDriver):
        super().__init__(main.downloads)
        self.main = main
        self.net = main.net
        self.portal_url, self.origin, self.base = main.portal_url, main.origin, main.base
        self.protocol, self.browser, self.profile = main.protocol, main.browser, main.profile
        self.firewall = main.firewall
        self._kept: dict = {"origin": self.origin, "all": "{}"}

    async def start(self) -> None: ...

    async def new_page(self) -> Page:
        return await self.main.new_page()

    async def goto(self, url: str) -> None:
        await super().goto(url)
        try:
            kept = await self.main._call({"cmd": "kept"})
            if kept != self._kept and (await self._call({"cmd": "keep", **kept}))["ok"]:
                self._kept = kept  # it stays in this browser and on this site, and is not logged
                await super().goto(url)
        except DriverError:
            pass  # the first tab is between two pages

    async def writes(self, allowed: bool) -> None:
        await self.main.writes(allowed)

    async def _click(self, target: Element) -> None:
        self._check(await self._call({"cmd": "activate", "target": self._target(target)}))  # the mouse would bring this tab to the front

    async def close(self) -> None:
        if self.page is not None:
            await self.page.close()
            self.page = None
