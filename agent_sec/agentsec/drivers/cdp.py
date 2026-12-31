"""Chromium, Chrome and Edge over the DevTools protocol."""

from __future__ import annotations

import json
import os
from pathlib import Path

from .base import HOLD, BrowserDriver, DriverError, Page, script
from .process import BrowserProcess, no_display
from .rpc import Rpc


class CDPPage(Page):
    def __init__(self, driver: "CDPDriver", target: str, session: str):
        self.driver, self.target, self.session = driver, target, session

    async def send(self, method: str, params: dict | None = None) -> dict:
        return await self.driver.rpc.send(method, params, sessionId=self.session)

    async def call(self, command: dict) -> dict:
        tree = await self.send("Page.getFrameTree")
        world = await self.send("Page.createIsolatedWorld", {"frameId": tree["frameTree"]["frame"]["id"], "worldName": "agentsec"})
        result = await self.send(
            "Runtime.evaluate",
            {"expression": script(command), "contextId": world["executionContextId"], "awaitPromise": True, "returnByValue": True},
        )
        if "exceptionDetails" in result:
            raise DriverError("the page could not be read")
        return json.loads(result["result"]["value"])

    async def navigate(self, url: str) -> None:
        result = await self.send("Page.navigate", {"url": url})
        if result.get("errorText"):
            raise DriverError(f"the page did not open: {result['errorText']}")

    async def click(self, x: int, y: int) -> None:
        await self.send("Page.bringToFront")  # input to a tab at the back stalls
        for kind, buttons in (("mouseMoved", 0), ("mousePressed", 1), ("mouseReleased", 0)):
            await self.send(
                "Input.dispatchMouseEvent",
                {"type": kind, "x": x, "y": y, "button": "none" if kind == "mouseMoved" else "left", "buttons": buttons, "clickCount": int(kind != "mouseMoved")},
            )

    async def close(self) -> None:
        await self.driver.rpc.send("Target.closeTarget", {"targetId": self.target})


class CDPDriver(BrowserDriver):
    protocol = "cdp"
    firewall = True

    def __init__(self, downloads: Path, executable: str, headless: bool = False):
        super().__init__(downloads)
        self.executable, self.headless = executable, headless or no_display()
        self.browser = Path(executable).stem.lower()
        self.process = BrowserProcess()
        self.profile = self.process.profile.name
        self.rpc = Rpc(self._event)

    async def start(self) -> None:
        args = [
            f"--user-data-dir={self.process.profile}", "--remote-debugging-port=0", "--no-first-run",
            "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--disable-background-networking",
            "--disable-features=Translate", "--password-store=basic", "--window-size=1280,900",
        ]
        if self.headless:
            args.append("--headless=new")
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            args.append("--no-sandbox")  # Chromium refuses to start as root otherwise
        await self.process.launch(self.executable, *args, "about:blank")
        port_file = self.process.profile / "DevToolsActivePort"

        async def probe() -> list[str] | None:
            lines = port_file.read_text().split() if port_file.exists() else []
            return lines if len(lines) == 2 else None

        port, path = await self.process.wait_for(probe)
        await self.rpc.connect(f"ws://127.0.0.1:{port}{path}")
        self.browser = (await self.rpc.send("Browser.getVersion"))["product"]
        # New windows start paused, so the firewall is in place before a pop-up loads anything.
        await self.rpc.send("Target.setAutoAttach", {"autoAttach": True, "waitForDebuggerOnStart": True, "flatten": True})

    async def new_page(self) -> CDPPage:
        target = (await self.rpc.send("Target.createTarget", {"url": "about:blank", "background": self.page is not None}))["targetId"]
        session = (await self.rpc.send("Target.attachToTarget", {"targetId": target, "flatten": True}))["sessionId"]
        page = CDPPage(self, target, session)
        await page.send("Page.enable")
        await page.send("Network.enable")
        await page.send("Network.setBypassServiceWorker", {"bypass": True})
        await page.send("Page.addScriptToEvaluateOnNewDocument", {"source": HOLD.read_text("utf-8")})
        await page.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})
        return page

    async def _event(self, msg: dict) -> None:
        method, p, session = msg["method"], msg.get("params", {}), msg.get("sessionId")
        if method == "Fetch.requestPaused":
            ok = self.net.allows(p["request"]["method"], p["request"]["url"], p["resourceType"] == "Document", p["request"].get("postData", ""))
            if ok:
                await self.rpc.send("Fetch.continueRequest", {"requestId": p["requestId"]}, sessionId=session)
            else:
                await self.rpc.send("Fetch.failRequest", {"requestId": p["requestId"], "errorReason": "BlockedByClient"}, sessionId=session)
        elif method == "Page.javascriptDialogOpening" and not self.net.resting:
            await self.rpc.send("Page.handleJavaScriptDialog", {"accept": self.net.answers(p["type"], p["message"])}, sessionId=session)
        elif method == "Target.attachedToTarget" and p.get("waitingForDebugger"):
            info = p["targetInfo"]
            popup = info["type"] == "page" and bool(info.get("openerId"))
            if popup:
                await self.rpc.send("Fetch.enable", {"patterns": [{"urlPattern": "*"}]}, sessionId=p["sessionId"])
            await self.rpc.send("Runtime.runIfWaitingForDebugger", sessionId=p["sessionId"])
            if popup:
                await self.rpc.send("Target.closeTarget", {"targetId": info["targetId"]})

    async def close(self) -> None:
        await self.rpc.close()
        await self.process.close()
