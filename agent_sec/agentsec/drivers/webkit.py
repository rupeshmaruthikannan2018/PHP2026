"""WebKit over WebDriver: safaridriver on macOS, WebKitWebDriver on Linux.

This protocol has no isolated script world and cannot block requests, so
`firewall` is False and the Policy Gate asks about every button instead.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from pathlib import Path

import aiohttp

from .base import HOLD, BrowserDriver, DriverError, Page, script
from .process import BrowserProcess


class WebDriverPage(Page):
    def __init__(self, driver: "WebKitDriver", handle: str):
        self.driver, self.handle = driver, handle

    async def _do(self, method: str, path: str, body: dict | None = None):
        async with self.driver.lock:
            await self.driver.command("POST", "/window", {"handle": self.handle})
            return await self.driver.command(method, path, body)

    async def call(self, command: dict) -> dict:
        value = await self._do("POST", "/execute/sync", {"script": f"return (async () => {{ {_returning(command)} }})();", "args": []})
        return json.loads(value)

    async def navigate(self, url: str) -> None:
        await self._do("POST", "/url", {"url": url})

    async def click(self, x: int, y: int) -> None:
        pointer = [{"type": "pointerMove", "duration": 0, "x": x, "y": y}, {"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}]
        await self._do("POST", "/actions", {"actions": [{"type": "pointer", "id": "mouse", "parameters": {"pointerType": "mouse"}, "actions": pointer}]})

    async def close(self) -> None:
        await self._do("DELETE", "/window")


def _returning(command: dict) -> str:
    source = script(command)
    if command["cmd"] == "hold":  # this protocol has no way to be there before the page's own scripts
        source = f"{HOLD.read_text('utf-8')}\n{source}"
    cut = source.rindex("\n;(async") + 2
    return f"{source[:cut]} return {source[cut:]};"


class WebKitDriver(BrowserDriver):
    protocol = "webkit"
    firewall = False

    def __init__(self, downloads: Path, executable: str, browser_binary: str = ""):
        super().__init__(downloads)
        self.executable, self.binary = executable, browser_binary
        self.browser = "safari" if sys.platform == "darwin" else "webkitgtk"
        self.process = BrowserProcess()
        self.profile = self.process.profile.name
        self.lock = asyncio.Lock()
        self.http: aiohttp.ClientSession | None = None
        self.session = ""

    async def _request(self, method: str, path: str, body: dict | None = None):
        assert self.http is not None
        try:
            async with self.http.request(method, self.service + path, json=body if method == "POST" else None) as r:
                value = (await r.json(content_type=None))["value"]
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError, TypeError) as e:
            raise DriverError(f"the WebKit driver did not answer ({type(e).__name__})") from None
        if isinstance(value, dict) and value.get("error"):
            raise DriverError(f"{value['error']}: {value.get('message', '')}")
        return value

    async def command(self, method: str, path: str, body: dict | None = None):
        for _ in range(3):
            try:
                return await self._request(method, f"/session/{self.session}{path}", body)
            except DriverError as e:
                if "unexpected alert open" not in str(e):
                    raise
            await self._answer_dialog()  # the command was refused, not carried out, so it is given again
        raise DriverError("the page keeps opening dialogs")

    async def _answer_dialog(self) -> None:
        at = f"/session/{self.session}/alert"
        try:
            yes = self.net.answers("confirm", str(await self._request("GET", at + "/text")))
            await self._request("POST", f"{at}/{'accept' if yes else 'dismiss'}", {})
        except DriverError:
            pass  # it has gone

    async def start(self) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.service = f"http://127.0.0.1:{port}"
        self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=45))
        await self.process.launch(self.executable, "-p", str(port))

        async def probe() -> bool:
            try:
                return "ready" in (await self._request("GET", "/status"))
            except DriverError:
                return False

        await self.process.wait_for(probe)
        caps: dict = {"unhandledPromptBehavior": "ignore"}
        if sys.platform == "darwin":
            caps["browserName"] = "safari"
        elif self.binary:
            caps["webkitgtk:browserOptions"] = {"binary": self.binary, "args": ["--automation"]}
        got = await self._request("POST", "/session", {"capabilities": {"alwaysMatch": caps}})
        self.session = got["sessionId"]
        self.browser = f"{got['capabilities']['browserName']}/{got['capabilities']['browserVersion']}"

    async def new_page(self) -> WebDriverPage:
        async with self.lock:
            if self.page is None:
                return WebDriverPage(self, await self.command("GET", "/window"))
            return WebDriverPage(self, (await self.command("POST", "/window/new", {"type": "tab"}))["handle"])

    async def close(self) -> None:
        if self.http is not None:
            if self.session:
                try:
                    await self._request("DELETE", f"/session/{self.session}")
                except DriverError:
                    pass
            await self.http.close()
        await self.process.close()
