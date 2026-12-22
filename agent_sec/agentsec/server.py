"""The sidecar: agent core, vault and confirmation endpoint on 127.0.0.1.

The panel talks to it over one WebSocket that must present the pairing code.
Web pages cannot use it: foreign origins and foreign host names are refused.
"""

from __future__ import annotations

import asyncio
import hmac
import itertools
import json
import os
import secrets
from pathlib import Path

from aiohttp import WSMsgType, web

from .attach import open_driver
from .audit import AuditLog
from .confirm import Confirmer
from .drivers.base import Driver, DriverError
from .drivers.extension import ExtensionDriver
from .drivers.negotiate import available
from .journal import Journal
from .planner import NvidiaPlanner, Planner, PlannerError
from .runner import Run
from .vault import Vault, origin_of

PANEL = Path(__file__).resolve().parents[1] / "extension"
PANEL_FILES = {"": "panel.html", "panel.html": "panel.html", "panel.css": "panel.css", "panel.js": "panel.js", "icons/icon128.png": "icons/icon128.png"}
EXTENSION_ORIGINS = ("chrome-extension://", "moz-extension://", "safari-web-extension://")
CONFIRM_SECONDS = 240


def pairing_code(folder: Path) -> str:
    path = folder / "pairing.code"
    if not path.exists():
        folder.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(18))
    return path.read_text().strip()


class Panel:
    """One connected panel."""

    def __init__(self, ws: web.WebSocketResponse):
        self.ws = ws
        self._ids = itertools.count(1)
        self._calls: dict[int, asyncio.Future] = {}

    async def send(self, message: dict) -> None:
        if not self.ws.closed:
            await self.ws.send_json(message)

    async def call(self, method: str, params: dict) -> dict:
        """Ask the extension to do something in the tab."""
        if self.ws.closed:
            raise DriverError("the extension panel was closed")
        n = next(self._ids)
        waiter = self._calls[n] = asyncio.get_running_loop().create_future()
        await self.send({"type": "driver_call", "id": n, "method": method, "params": params})
        try:
            answer = await asyncio.wait_for(waiter, 45)
        except TimeoutError:
            raise DriverError("the extension did not answer") from None
        finally:
            self._calls.pop(n, None)
        if answer.get("error"):
            raise DriverError(str(answer["error"])[:200])
        return answer.get("result") or {}

    def answer(self, message: dict) -> None:
        waiter = self._calls.get(message.get("id"))
        if waiter and not waiter.done():
            waiter.set_result(message)

    def gone(self) -> None:
        for waiter in self._calls.values():
            if not waiter.done():
                waiter.set_result({"error": "the extension panel was closed"})


class Sidecar:
    def __init__(self, folder: Path, port: int, *, headless: bool = False, portal_api: str = "", planner: Planner | None = None):
        self.folder, self.port, self.headless, self.portal_api = folder, port, headless, portal_api
        self.code = pairing_code(folder)
        self.vault = Vault(folder / "vault")
        self.planner = planner
        self._confirm_key = secrets.token_urlsafe(24)
        self._questions: dict[str, tuple[Panel, dict, asyncio.Future]] = {}
        self._panel: Panel | None = None  # the panel that owns the current run
        self._run: asyncio.Task | None = None
        journal = Journal(folder / "journal.jsonl")
        self.crashed = journal.unresolved()
        for run_id, step_id in self.crashed:
            journal.result(run_id, step_id, "INDETERMINATE")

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
        if self._panel is None or self._panel.ws.closed:
            return web.json_response({"approved": False, "action_hash": q["action_hash"]})
        qid = secrets.token_hex(8)
        waiter = asyncio.get_running_loop().create_future()
        self._questions[qid] = (self._panel, q, waiter)
        await self._panel.send({"type": "confirm", "id": qid, "seconds": CONFIRM_SECONDS, **q})
        try:
            approved = await asyncio.wait_for(waiter, CONFIRM_SECONDS)
        except TimeoutError:
            approved = False
            await self._panel.send({"type": "confirm_closed", "id": qid})
        finally:
            self._questions.pop(qid, None)
        return web.json_response({"approved": approved is True, "action_hash": q["action_hash"]})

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
        panel = Panel(ws)
        await self._ready(panel)
        async for msg in ws:
            if msg.type is not WSMsgType.TEXT:
                continue
            try:
                await self._message(panel, json.loads(msg.data))
            except (ValueError, KeyError, TypeError, PermissionError) as e:
                await panel.send({"type": "problem", "text": str(e) if isinstance(e, (ValueError, PermissionError)) else "That message was not understood."})
        panel.gone()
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
        notes = [f"An action in {run} was sent before the agent stopped unexpectedly. Its outcome is unknown, so check the portal." for run, _ in self.crashed]
        self.crashed = []
        await panel.send(
            {
                "type": "ready", "model": model, "problem": problem, "logins": self.vault.origins(), "notes": notes,
                "browsers": [{"key": c.key, "label": c.label, "protocol": c.protocol} for c in available()],
                "running": bool(self._run and not self._run.done()),
            }
        )

    async def _message(self, panel: Panel, m: dict) -> None:
        kind = m["type"]
        if kind == "driver_result":
            panel.answer(m)
        elif kind == "confirm_answer":
            owner, _, waiter = self._questions.get(m["id"], (None, None, None))
            if owner is panel and waiter and not waiter.done():
                waiter.set_result(m.get("approved") is True)
        elif kind == "save_login":
            if not m["username"] or not m["password"]:
                raise ValueError("Enter both the user name and the password.")
            self.vault.store(m["url"], m["username"], m["password"])
            await panel.send({"type": "logins", "logins": self.vault.origins()})
        elif kind == "forget_login":
            self.vault.forget(m["url"])
            await panel.send({"type": "logins", "logins": self.vault.origins()})
        elif kind == "stop" and self._panel is panel and self._run:
            self._run.cancel()
        elif kind == "start":
            if self._run and not self._run.done():
                raise ValueError("A run is already in progress.")
            if self.planner is None:
                raise ValueError("NVIDIA_API_KEY is not set, so there is no model to plan with.")
            if not str(m["request"]).strip():
                raise ValueError("Say what you want done first.")
            origin_of(m["url"])
            self._panel = panel
            self._run = asyncio.create_task(self._start(panel, m))

    # --------------------------------------------------------------------- run

    async def _start(self, panel: Panel, m: dict) -> None:
        events: asyncio.Queue = asyncio.Queue()

        async def forward() -> None:
            while (event := await events.get()) is not None:
                await panel.send(event)

        sender = asyncio.create_task(forward())
        emit = events.put_nowait
        confirmer = Confirmer(f"http://127.0.0.1:{self.port}/api/confirm", self._confirm_key, CONFIRM_SECONDS + 10)
        downloads = self.folder / "downloads"
        driver: Driver | None = None
        task_id = f"task_{secrets.token_hex(4)}"  # for a run that never starts
        try:
            if m.get("browser") == "tab":
                driver = ExtensionDriver(downloads, panel.call, str(m.get("agent", "browser"))[:60], int(m["tab"]), m.get("firewall") is True)
                await driver.attach(m["url"])
            else:
                driver = await open_driver(m["browser"], m["url"], downloads, confirmer, lambda t: emit({"type": "note", "text": t}), self.headless, log=AuditLog(self.folder / "audit" / "attach.jsonl", "attach"))
            assert self.planner is not None
            run = Run(
                request=m["request"], portal_url=m["url"], driver=driver, planner=self.planner, confirmer=confirmer,
                vault=self.vault, folder=self.folder, on_event=emit, portal_api=self.portal_api,
            )
            await run.run()
        except DriverError as e:
            emit({"type": "report", "report": {"task_id": task_id, "status": "not_done", "summary": f"The browser could not be used: {e}."}})
        except asyncio.CancelledError:
            emit({"type": "report", "report": {"task_id": task_id, "status": "not_done", "summary": "You stopped the run before it began."}})
        except Exception as e:
            emit({"type": "report", "report": {"task_id": task_id, "status": "not_done", "summary": f"The run could not start ({type(e).__name__})."}})
        finally:
            if driver is not None:
                await driver.close()
            events.put_nowait(None)
            await sender

    def app(self) -> web.Application:
        app = web.Application(middlewares=[self._guard])
        app.router.add_get("/ws", self._socket)
        app.router.add_post("/api/confirm", self._confirm)
        app.router.add_get("/{name:.*}", self._file)

        async def stop(_: web.Application) -> None:
            if self._run and not self._run.done():
                self._run.cancel()
                await asyncio.gather(self._run, return_exceptions=True)

        app.on_shutdown.append(stop)
        return app
