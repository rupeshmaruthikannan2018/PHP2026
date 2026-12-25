"""The sidecar: agent core, vault and confirmation endpoint on 127.0.0.1.

The panel talks to it over one WebSocket that must present the pairing code.
Web pages cannot use it: foreign origins and foreign host names are refused.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import secrets
from pathlib import Path

from aiohttp import WSMsgType, web

from .attach import open_driver
from .audit import AuditLog
from .confirm import Confirmer
from .core import CONFIRM_SECONDS, Core, Panel
from .drivers.base import Driver
from .drivers.negotiate import available
from .planner import NvidiaPlanner, Planner, PlannerError
from .promptshield import PromptShield
from .settings import Settings
from .vault import Vault, origin_of

PANEL = Path(__file__).resolve().parents[1] / "extension"
PANEL_FILES = {"": "panel.html", "panel.html": "panel.html", "panel.css": "panel.css", "panel.js": "panel.js", "icons/icon128.png": "icons/icon128.png"}
EXTENSION_ORIGINS = ("chrome-extension://", "moz-extension://", "safari-web-extension://")


def pairing_code(folder: Path) -> str:
    path = folder / "pairing.code"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(18))
    return path.read_text().strip()


class SocketPanel(Panel):
    def __init__(self, ws: web.WebSocketResponse):
        super().__init__()
        self.ws = ws

    @property
    def closed(self) -> bool:
        return self.ws.closed

    async def send(self, message: dict) -> None:
        if not self.ws.closed:
            await self.ws.send_json(message)


class Sidecar(Core):
    def __init__(self, folder: Path, port: int, *, headless: bool = False, portal_api: str = "", planner: Planner | None = None):
        super().__init__(folder, Vault(folder / "vault"), planner)
        self.port, self.headless, self.portal_api = port, headless, portal_api
        self.code = pairing_code(folder)
        self._confirm_key = secrets.token_urlsafe(24)
        self._panels: set[Panel] = set()
        self.settings = Settings.load(folder)
        self._shield: PromptShield | None = None
        self._shield_state = {"state": "off", "text": ""}
        self._shield_task: asyncio.Task | None = None

    # ------------------------------------------------------------- PromptShield

    def _set_shield(self, folder: str) -> None:
        if self._shield_task:
            self._shield_task.cancel()
        if self._shield:
            self._shield.close()
        self._shield, self._shield_task = None, None
        self._shield_state = {"state": "off", "text": ""}
        if folder:
            try:
                self._shield = PromptShield(folder)
            except ValueError as e:
                self._shield_state = {"state": "failed", "text": str(e)}
                return
            self._shield_state = {"state": "starting", "text": ""}
            self._shield_task = asyncio.create_task(self._test_shield(self._shield))

    async def _test_shield(self, shield: PromptShield) -> None:
        problem = await asyncio.to_thread(shield.test)
        if shield is self._shield:
            self._shield_state = {"state": "failed" if problem else "on", "text": problem}
            for panel in list(self._panels):
                await panel.send({"type": "shield", **self._shield_state})

    # -------------------------------------------------------------------- http

    @web.middleware
    async def _guard(self, request: web.Request, handler):
        if request.host not in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            raise web.HTTPForbidden(text="unknown host")
        origin = request.headers.get("Origin")
        own = (f"http://127.0.0.1:{self.port}", f"http://localhost:{self.port}")
        if origin and origin not in own and not origin.startswith(EXTENSION_ORIGINS):
            raise web.HTTPForbidden(text="unknown origin")
        response = await handler(request)
        if not isinstance(response, web.WebSocketResponse):
            response.headers["Content-Security-Policy"] = "default-src 'self'; connect-src 'self' ws:; frame-ancestors 'none'"
            response.headers["X-Content-Type-Options"] = "nosniff"
            response.headers["Cache-Control"] = "no-store"
        return response

    async def _file(self, request: web.Request) -> web.StreamResponse:
        name = PANEL_FILES.get(request.match_info["name"])
        if not name or not (PANEL / name).is_file():
            raise web.HTTPNotFound
        return web.FileResponse(PANEL / name)

    async def _confirm(self, request: web.Request) -> web.Response:
        """POST /api/confirm. Waits for the student, and answers no when unsure."""
        given = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if not hmac.compare_digest(given.encode(), self._confirm_key.encode()):
            raise web.HTTPUnauthorized
        q = await request.json()
        return web.json_response({"approved": await self.ask(q), "action_hash": q["action_hash"]})

    # --------------------------------------------------------------- websocket

    async def _socket(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(max_msg_size=16 * 1024 * 1024, heartbeat=20)
        await ws.prepare(request)
        try:
            hello = json.loads((await ws.receive(timeout=10)).data)
            good = hello.get("type") == "auth" and hmac.compare_digest(str(hello.get("code", "")).encode(), self.code.encode())
        except (TimeoutError, TypeError, ValueError, AttributeError):
            good = False
        if not good:
            await ws.close(code=4401, message=b"wrong pairing code")
            return ws
        panel = SocketPanel(ws)
        self._panels.add(panel)
        await self._ready(panel)
        async for msg in ws:
            if msg.type is not WSMsgType.TEXT:
                continue
            try:
                message = json.loads(msg.data)
            except ValueError:
                message = {}
            await self.handle(panel, message)
        panel.gone()
        self._panels.discard(panel)
        for owner, _, waiter in list(self._questions.values()):
            if owner is panel and not waiter.done():
                waiter.set_result(False)  # closing the panel is a no
        if self._panel is panel:
            if self._run and not self._run.done():
                self._run.cancel()
            self._panel = None
        return ws

    async def _ready(self, panel: Panel) -> None:
        model, problem = "", ""
        if self.planner is None:
            try:
                self.planner = NvidiaPlanner()
            except PlannerError as e:
                problem = f"{e}. Set it in the terminal that runs the agent, then restart."
        if self.planner is not None:
            model = self.planner.name or "NVIDIA (chosen at first run)"
        await panel.send(
            {
                "type": "ready", "model": model, "problem": problem, "logins": self.vault.origins(), "details": self.vault.details(),
                "settings": self.settings.model_dump(), "shield": self._shield_state,
                "browsers": [{"key": c.key, "label": c.label, "protocol": c.protocol} for c in available()],
                "running": bool(self._run and not self._run.done()),
            }
        )
        await self._send_unfinished(panel)

    async def _other(self, panel: Panel, m: dict) -> None:
        if m["type"] == "save_settings":
            new = Settings(promptshield=str(m["promptshield"]).strip(), report_to=str(m["report_to"]).strip())
            if new.report_to:
                origin_of(new.report_to)
            if new.promptshield != self.settings.promptshield or self._shield_state["state"] == "failed":
                if self._run and not self._run.done():
                    raise ValueError("Wait for the run to end before you change PromptShield.")
                self._set_shield(new.promptshield)
            self.settings = new
            new.save(self.folder)
            await panel.send({"type": "shield", **self._shield_state})

    # --------------------------------------------------------------------- run

    def _confirmer(self) -> Confirmer:
        return Confirmer(f"http://127.0.0.1:{self.port}/api/confirm", self._confirm_key, CONFIRM_SECONDS + 10)

    async def _open(self, m: dict, confirmer: Confirmer, emit) -> Driver:
        log = AuditLog(self.folder / "audit" / "attach.jsonl", "attach")
        return await open_driver(m["browser"], m["url"], self.downloads, confirmer, lambda t: emit({"type": "note", "text": t}), self.headless, log=log)

    def _report_to(self) -> str:
        return self.portal_api or self.settings.report_to

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._guard])
        app.router.add_get("/ws", self._socket)
        app.router.add_post("/api/confirm", self._confirm)
        app.router.add_get("/{name:.*}", self._file)

        async def stop(_: web.Application) -> None:
            if self._run and not self._run.done():
                self._run.cancel()
                await asyncio.gather(self._run, return_exceptions=True)
            self._set_shield("")
            if isinstance(self.planner, NvidiaPlanner):
                self.planner.close()

        async def start(_: web.Application) -> None:
            self._set_shield(self.settings.promptshield)

        app.on_startup.append(start)
        app.on_shutdown.append(stop)
        return app
