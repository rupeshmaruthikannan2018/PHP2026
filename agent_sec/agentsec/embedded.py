"""The agent inside the Android app, where Python runs in a web worker (Pyodide).

There is no server, no pairing and no second process. The app supplies the bridge:
it holds the NVIDIA key and the encrypted logins, sends the model requests, and
moves the pages. This side never sees the key.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import model_client
from .confirm import Confirmer
from .core import Core, Panel
from .journal import Journal
from .planner import NvidiaPlanner, Planner, PlannerError
from .ps11 import PortalRun
from .vault import Vault


class AppPanel(Panel):
    def __init__(self, bridge: Any):
        super().__init__()
        self.bridge = bridge

    async def send(self, message: dict) -> None:
        self.bridge.post(json.dumps(message))


class AppVault(Vault):
    """The app encrypts what `keep_logins` hands it, with a key from the Android Keystore."""

    def __init__(self, bridge: Any, saved: str):
        self.bridge = bridge
        self._data: dict[str, dict[str, str]] = json.loads(saved or "{}")
        self._leases, self._held = {}, {}

    def _load(self) -> dict[str, dict[str, str]]:
        return dict(self._data)

    def _save(self, data: dict[str, dict[str, str]]) -> None:
        self._data = data
        self.bridge.keep_logins(json.dumps(data))


class AppPlanner(NvidiaPlanner):
    def __init__(self) -> None:
        self.name, self.chosen_by_user = "", False

    async def _ask(self, message: dict) -> dict:
        try:
            return await model_client.answer(message)
        except model_client.ModelError as e:
            raise PlannerError(str(e)) from None

    def close(self) -> None: ...


class AppConfirmer(Confirmer):
    """Asks in the panel of this app. There is no address that anything else could answer at."""

    def __init__(self, core: Core):
        self.core = core

    async def ask(self, **question) -> bool:
        return await self.core.ask(question)


class Agent(Core):
    def __init__(self, bridge: Any, folder: str, saved_logins: str, has_key: bool, planner: Planner | None = None):
        super().__init__(Path(folder), AppVault(bridge, saved_logins), planner or (AppPlanner() if has_key else None))
        self.bridge = bridge
        self.downloads = Path("/Download")
        self.panel = AppPanel(bridge)
        Journal.settle = self._settle
        model_client.send = self._http

    async def _settle(self) -> None:
        await self.bridge.persist()

    async def _http(self, method: str, path: str, body: dict | None, timeout: float) -> tuple[int, dict]:
        reply = json.loads(await self.bridge.http(method, path, json.dumps(body) if body else "", timeout))
        if reply.get("error"):
            raise ConnectionError(reply["error"])
        return reply["status"], json.loads(reply["body"]) if reply["status"] == 200 else {}

    def _confirmer(self) -> Confirmer:
        return AppConfirmer(self)

    async def _save_file(self, panel: Panel, name: str, data: bytes) -> None:
        self.bridge.save_file(name, data)
        await panel.send({"type": "saved_file", "text": f"Saved in your downloads as {name}"})

    async def ready(self) -> None:
        await self.panel.send(
            {
                "type": "ready", "model": "" if self.planner is None else self.planner.name or "NVIDIA",
                "problem": "" if self.planner else "Open Settings and enter your NVIDIA key.",
                "logins": self.vault.origins(), "details": self.vault.details(), "browsers": [], "running": False,
            }
        )
        await self._send_unfinished(self.panel)

    async def receive(self, text: str) -> None:
        await self.handle(self.panel, json.loads(text))

    async def _message(self, panel: Panel, m: dict) -> None:
        if m["type"] == "start" and PortalRun.find(str(m.get("url", ""))):
            raise ValueError("PS-11 test runs need the agent on a computer.")
        await super()._message(panel, m)

    async def _other(self, panel: Panel, m: dict) -> None:
        if m["type"] == "key":
            if self._run and not self._run.done():
                raise ValueError("Wait for the run to end before you change the key.")
            self.planner = AppPlanner() if m["has"] else None
            if self.planner:
                try:
                    await self.planner.choose_model()  # a wrong key is found now, not in the middle of the first task
                except PlannerError as e:
                    if "did not accept" in str(e):
                        self.planner = None
                        await panel.send({"type": "key_refused"})
                        return
            await self.ready()

    async def _start(self, panel: Panel, m: dict) -> None:
        try:
            await super()._start(panel, m)
        finally:
            for f in sorted(self.downloads.glob("*")) if self.downloads.is_dir() else []:
                self.bridge.save_file(f.name, f.read_bytes())
                f.unlink()
            await self._settle()
