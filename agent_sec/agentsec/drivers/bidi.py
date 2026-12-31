"""Firefox over WebDriver BiDi."""

from __future__ import annotations

import json
from pathlib import Path

from .base import HOLD, BrowserDriver, DriverError, Page, script
from .process import BrowserProcess, no_display
from .rpc import Rpc

_PREFS = {
    "browser.shell.checkDefaultBrowser": False,
    "browser.startup.homepage_override.mstone": "ignore",
    "browser.aboutwelcome.enabled": False,
    "datareporting.policy.dataSubmissionEnabled": False,
    "toolkit.telemetry.enabled": False,
    "app.normandy.enabled": False,
    "signon.rememberSignons": False,
    "dom.serviceWorkers.enabled": False,
    "remote.active-protocols": 1,
}


class BiDiPage(Page):
    def __init__(self, driver: "BiDiDriver", context: str):
        self.driver, self.context = driver, context

    async def call(self, command: dict) -> dict:
        result = await self.driver.rpc.send(
            "script.evaluate",
            {"expression": script(command), "target": {"context": self.context, "sandbox": "agentsec"}, "awaitPromise": True},
        )
        if result.get("type") != "success":
            raise DriverError("the page could not be read")
        return json.loads(result["result"]["value"])

    async def navigate(self, url: str) -> None:
        await self.driver.rpc.send("browsingContext.navigate", {"context": self.context, "url": url, "wait": "interactive"})

    async def click(self, x: int, y: int) -> None:
        # BiDi only sends input to the tab in front.
        await self.driver.rpc.send("browsingContext.activate", {"context": self.context})
        pointer = [{"type": "pointerMove", "x": x, "y": y}, {"type": "pointerDown", "button": 0}, {"type": "pointerUp", "button": 0}]
        await self.driver.rpc.send(
            "input.performActions",
            {"context": self.context, "actions": [{"type": "pointer", "id": "mouse", "parameters": {"pointerType": "mouse"}, "actions": pointer}]},
        )

    async def close(self) -> None:
        self.driver.ours.discard(self.context)
        await self.driver.rpc.send("browsingContext.close", {"context": self.context})


class BiDiDriver(BrowserDriver):
    protocol = "bidi"
    firewall = True

    def __init__(self, downloads: Path, executable: str, headless: bool = False):
        super().__init__(downloads)
        self.executable, self.headless = executable, headless or no_display()
        self.browser = "firefox"
        self.process = BrowserProcess()
        self.profile = self.process.profile.name
        self.rpc = Rpc(self._event)
        self.ours: set[str] = set()

    async def start(self) -> None:
        prefs = "".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n" for k, v in _PREFS.items())
        (self.process.profile / "user.js").write_text(prefs, "utf-8")
        args = ["--no-remote", "--profile", str(self.process.profile), "--remote-debugging-port", "0"]
        await self.process.launch(self.executable, *args, *(["--headless"] if self.headless else []), "about:blank")
        port_file = self.process.profile / "WebDriverBiDiServer.json"

        async def probe() -> dict | None:
            try:
                return json.loads(port_file.read_text())
            except (OSError, ValueError):
                return None

        at = await self.process.wait_for(probe, 60)
        await self.rpc.connect(f"ws://{at.get('ws_host', '127.0.0.1')}:{at['ws_port']}/session")
        session = await self.rpc.send("session.new", {"capabilities": {"alwaysMatch": {"unhandledPromptBehavior": {"default": "ignore"}}}})
        caps = session["capabilities"]
        self.browser = f"{caps['browserName']}/{caps['browserVersion']}"
        await self.rpc.send("session.subscribe", {"events": ["network.beforeRequestSent", "browsingContext.contextCreated", "browsingContext.userPromptOpened"]})
        await self.rpc.send("script.addPreloadScript", {"functionDeclaration": f"() => {{ {HOLD.read_text('utf-8')} }}"})
        await self.rpc.send("network.addIntercept", {"phases": ["beforeRequestSent"]})

    async def new_page(self) -> BiDiPage:
        context = (await self.rpc.send("browsingContext.create", {"type": "tab"}))["context"]
        self.ours.add(context)
        return BiDiPage(self, context)

    async def _event(self, msg: dict) -> None:
        method, p = msg["method"], msg.get("params", {})
        if method == "network.beforeRequestSent" and p.get("isBlocked"):
            request = p["request"]
            # Requests of Firefox itself have no page context; only pages are policed.
            ok = not p.get("context") or self.net.allows(request["method"], request["url"], bool(p.get("navigation")))
            await self.rpc.send("network.continueRequest" if ok else "network.failRequest", {"request": request["request"]})
        elif method == "browsingContext.userPromptOpened" and not self.net.resting:
            await self.rpc.send("browsingContext.handleUserPrompt", {"context": p["context"], "accept": self.net.answers(p["type"], p["message"])})
        elif method == "browsingContext.contextCreated" and p.get("originalOpener") and p["context"] not in self.ours:
            await self.rpc.send("browsingContext.close", {"context": p["context"]})

    async def close(self) -> None:
        await self.rpc.close()
        await self.process.close()
