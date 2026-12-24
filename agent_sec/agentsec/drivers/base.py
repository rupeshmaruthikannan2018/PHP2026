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
from ..vault import Vault, origin_of

EXTRACTOR = Path(__file__).resolve().parents[2] / "extension" / "extractor.js"
VerifyToken = Callable[[Token | None, AuthorizedStep], None]


class DriverError(Exception):
    pass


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


class Firewall:
    """Decides which requests may leave the browser. Shared by the CDP and BiDi adapters."""

    def __init__(self) -> None:
        self.origin = ""
        self.writes_open = False
        self.blocked: list[str] = []

    def allows(self, method: str, url: str, is_document: bool) -> bool:
        p = urlsplit(url)
        if p.scheme not in ("http", "https"):
            return True
        same = origin_of(url) == self.origin
        if method.upper() in ("GET", "HEAD", "OPTIONS"):
            acts = is_document and p.query and domain.action_class(re.sub(r"\W+", " ", unquote(f"{p.path} {p.query}")).replace("_", " ")) in ("register", "drop", "pay", "transfer")
            ok = (same or not is_document) and (self.writes_open or not acts)
        else:
            ok = same and self.writes_open
        if not ok and (same or is_document):  # beacons to other sites are dropped without a word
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

    async def _call(self, command: dict) -> dict:
        if self.page is None:
            raise DriverError("no page is open")
        result = await self.page.call(command)
        if not isinstance(result, dict):
            raise DriverError("the page did not answer")
        return result

    async def goto(self, url: str) -> None:
        if self.page is None:
            self.page = await self.new_page()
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
        if obs.origin != self.origin:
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
        return {"role": e.role, "name": e.name, "scope": e.scope}

    @staticmethod
    def _check(result: dict) -> dict:
        if result.get("error"):
            raise DriverError(str(result["error"]))
        return result

    async def inspect(self, target: Element) -> dict:
        return self._check(await self._call({"cmd": "inspect", "target": self._target(target)}))["element"]

    async def _click(self, target: Element) -> None:
        assert self.page is not None
        at = self._check(await self._call({"cmd": "point", "target": self._target(target)}))
        await self.page.click(at["x"], at["y"])

    async def point_out(self, target: Element | None, caption: str = "", stay: float = 6) -> None:
        if not self.live:
            return
        try:
            await self._call({"cmd": "show", "target": target and self._target(target), "caption": caption, "stay": int(stay * 1000)})
        except DriverError:
            pass  # only a drawing: never a reason to stop

    async def _press(self, target: Element) -> None:
        if target.enter:
            self._check(await self._call({"cmd": "enter", "target": self._target(target)}))
        else:
            await self._click(target)

    async def execute_read_only(self, action: str, target: Element | None, value: str | None) -> str:
        if action == "observe" or target is None:
            return "ok"
        verb = {"type": f'Typing "{value}" in', "select": f'Choosing "{value}" in', "enter": "Pressing Enter in"}.get(action, "Opening" if target.role == "link" else "Pressing")
        await self.point_out(target, f'{verb} "{target.name}"')
        if action == "type":
            self._check(await self._call({"cmd": "fill", "target": self._target(target), "value": value, "slow": self.live}))
            return "ok"
        if action == "select":
            self._check(await self._call({"cmd": "choose", "target": self._target(target), "value": value}))
            return "ok"
        if target.attachment:
            return await self._download(target)
        if target.role == "link" and target.href.startswith("http") and not target.href.startswith(self.base):
            raise DriverError("that link leaves the portal")
        blocked = len(self.net.blocked)
        await self._press(target)
        try:
            await self._settle()
            here = (await self._call({"cmd": "ready"}))["url"]
        except DriverError:
            here = ""
        if not here.startswith(self.origin + "/"):
            await self.goto(self.portal_url)  # a blocked page load leaves the browser's error page
            return "blocked_write"
        # A "read-only" control may still try to change something.
        return "blocked_write" if len(self.net.blocked) > blocked else "ok"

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

    async def _send(self, target: Element) -> None:
        await self.writes(True)
        try:
            await self._press(target)
            await self._settle()
            await asyncio.sleep(self.linger)
        finally:
            await self.writes(False)

    async def _submit_login(self, username: str, password: str) -> None:
        assert self.page is not None
        at = self._check(await self._call({"cmd": "login", "origin": self.origin, "username": username, "password": password}))
        await self.page.click(at["x"], at["y"])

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
            await self._submit_login(username, password)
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

    async def start(self) -> None: ...

    async def new_page(self) -> Page:
        return await self.main.new_page()

    async def writes(self, allowed: bool) -> None:
        await self.main.writes(allowed)

    async def close(self) -> None:
        if self.page is not None:
            await self.page.close()
            self.page = None
