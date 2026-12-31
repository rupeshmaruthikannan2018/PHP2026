"""Drives a tab of the student's own browser through the installed extension."""

from __future__ import annotations

from pathlib import Path
from typing import Awaitable, Callable

from ..gate import AuthorizedStep, Token
from ..models import Element
from .base import BrowserDriver, DriverError, Page

Channel = Callable[[str, dict], Awaitable[dict]]


class ExtensionPage(Page):
    def __init__(self, channel: Channel, tab: int):
        self.channel, self.tab = channel, tab

    async def call(self, command: dict) -> dict:
        return await self.channel("call", {"tab": self.tab, "command": command})

    async def navigate(self, url: str) -> None:
        await self.channel("navigate", {"tab": self.tab, "url": url})

    async def click(self, x: int, y: int) -> None:
        raise DriverError("extension clicks go through `activate`")

    async def close(self) -> None:
        await self.channel("close_tab", {"tab": self.tab})


class ExtensionDriver(BrowserDriver):
    protocol = "extension"

    def __init__(self, downloads: Path, channel: Channel, browser: str, tab: int, firewall: bool):
        super().__init__(downloads)
        self.channel, self.browser, self.tab, self.firewall = channel, browser, tab, firewall
        self.profile = "your own profile"
        self._hash = ""

    async def start(self) -> None:
        # Blocks every write from this tab until the gate opens it for one action.
        await self.channel("guard", {"tab": self.tab, "origin": self.origin})

    async def new_page(self) -> ExtensionPage:
        if self.page is None:
            return ExtensionPage(self.channel, self.tab)
        made = await self.channel("new_tab", {"origin": self.origin})
        return ExtensionPage(self.channel, made["tab"])

    async def goto(self, url: str) -> None:
        if self.page is None:
            self.page = await self.new_page()
            here = await self.page.call({"cmd": "ready"})
            if here["url"].startswith(self.origin + "/"):
                await self._settle()  # work from the page the student already has open
                return
        await super().goto(url)

    async def writes(self, allowed: bool) -> None:
        # The extension opens writes only for an action the student approved in it.
        await self.channel("writes", {"allowed": allowed, "action_hash": self._hash, "about": self.net.about})

    async def rest(self, on: bool) -> None:
        await self.channel("rest", {"on": on})
        await super().rest(on)

    async def _notes(self) -> None:
        got = await self.channel("notes", {})
        for text in got.get("dialogs", []):
            self.net.answers("prompt", text)  # it was answered with Cancel
        for method, url in got.get("blocked", []):
            self.net.allows(method, url, False)

    async def allow_loading(self, urls: list[str], action_hash: str) -> None:
        await self.channel("loading", {"urls": urls, "action_hash": action_hash})
        await super().allow_loading(urls, action_hash)

    async def _click(self, target: Element) -> None:
        self._check(await self._call({"cmd": "activate", "target": self._target(target)}))

    async def execute_irreversible(self, step: AuthorizedStep, target: Element, token: Token | None) -> None:
        self.verify_token(token, step)
        self._hash = step.action_hash
        try:
            await self._send(target)
        finally:
            self._hash = ""

    async def _submit_login(self, origin: str, username: str, password: str, second: bool) -> str:
        return self._check(await self._call({"cmd": "login", "origin": origin, "username": username, "password": password, "second": second, "activate": True}))["step"]

    async def reauthenticate(self, vault, handle) -> bool:
        self._hash = "sign-in"
        try:
            return await super().reauthenticate(vault, handle)
        finally:
            self._hash = ""

    async def close(self) -> None:
        try:
            await self.channel("release", {})
        except DriverError:
            pass  # the panel was closed; the extension drops its rules on its own
