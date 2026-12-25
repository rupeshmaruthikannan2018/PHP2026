"""The agent core behind a panel: runs, questions, unfinished actions and logins.

It has two homes. `server.py` puts it behind a WebSocket on the computer, and
`embedded.py` runs it inside the Android app. Nothing here may need a socket,
a thread or another process.
"""

from __future__ import annotations

import asyncio
import csv
import io
import itertools
import json
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from .drivers.base import Driver, DriverError
from .drivers.extension import ExtensionDriver
from .journal import Journal
from .planner import Planner
from .site_run import prepare
from .vault import Vault, origin_of

CONFIRM_SECONDS = 240


def as_csv(rows: list[list[str]]) -> bytes:
    """For Excel and Sheets. Text from a page that would run as a formula is kept as text."""
    out = io.StringIO()
    csv.writer(out).writerows([("'" + c if c[:1] in "=+-@\t" and not re.fullmatch(r"[-+]?[\d.,]+", c) else c) if c else "" for c in row] for row in rows)
    return b"\xef\xbb\xbf" + out.getvalue().encode()


class Panel:
    """One connected panel."""

    patience: float | None = 120  # seconds for one call into the tab, where the site may ask "Are you sure?"

    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self._calls: dict[int, asyncio.Future] = {}

    @property
    def closed(self) -> bool:
        return False

    async def send(self, message: dict) -> None:
        raise NotImplementedError

    async def call(self, method: str, params: dict) -> dict:
        """Ask the extension to do something in the tab."""
        if self.closed:
            raise DriverError("the extension panel was closed")
        n = next(self._ids)
        waiter = self._calls[n] = asyncio.get_running_loop().create_future()
        await self.send({"type": "driver_call", "id": n, "method": method, "params": params})
        try:
            answer = await asyncio.wait_for(waiter, self.patience)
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


class Core:
    def __init__(self, folder: Path, vault: Vault, planner: Planner | None = None):
        self.folder, self.vault, self.planner = folder, vault, planner
        self.downloads = folder / "downloads"
        self._questions: dict[str, tuple[Panel, dict, asyncio.Future]] = {}
        self._panel: Panel | None = None  # the panel that owns the current run
        self._run: asyncio.Task | None = None
        self._shield = None
        self._list: list[list[str]] = []  # the entries of the last answer, to be saved as a file
        self._list_name = "list.csv"

    # ------------------------------------------------- what each home supplies

    def _confirmer(self):
        raise NotImplementedError

    async def _open(self, m: dict, confirmer, emit: Callable[[dict], None]) -> Driver:
        raise DriverError("only the open tab can be used here")

    def _report_to(self) -> str:
        return ""

    # ------------------------------------------------------------ after a crash

    def _unfinished(self) -> list[dict]:
        """Actions that were sent but never checked, with what is needed to check them."""
        if self._run and not self._run.done():
            return []
        out = []
        for run_id, step_id in Journal(self.folder / "journal.jsonl").unresolved():
            try:
                record = json.loads((self.folder / "pending" / f"{run_id}.json").read_text("utf-8"))
            except (OSError, ValueError):
                record = {"run_id": run_id, "step_id": step_id}
            out.append(record)
        return out

    def _dismiss(self, run_id: str) -> None:
        journal = Journal(self.folder / "journal.jsonl")
        for r, s in journal.unresolved():
            if r == run_id:
                journal.result(r, s, "INDETERMINATE")
                (self.folder / "pending" / f"{r}.json").unlink(missing_ok=True)

    async def _send_unfinished(self, panel: Panel) -> None:
        items = [{"run_id": r["run_id"], "request": r.get("request", ""), "url": r.get("url", "")} for r in self._unfinished()]
        await panel.send({"type": "unfinished", "items": items})

    # --------------------------------------------------------------- questions

    async def ask(self, q: dict) -> bool:
        """Waits for the person, and answers no when unsure."""
        if self._panel is None or self._panel.closed:
            return False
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
        return approved is True

    # ---------------------------------------------------------------- messages

    async def handle(self, panel: Panel, m: dict) -> None:
        try:
            await self._message(panel, m)
        except (ValueError, KeyError, TypeError, PermissionError) as e:
            await panel.send({"type": "problem", "text": str(e) if isinstance(e, (ValueError, PermissionError)) else "That message was not understood."})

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
        elif kind == "save_detail":
            self.vault.keep_detail(str(m["name"]), str(m["value"]))
            await panel.send({"type": "details", "details": self.vault.details()})
        elif kind == "save_list":
            if not self._list:
                raise ValueError("There is no list to save.")
            await self._save_file(panel, self._list_name, as_csv(self._list))
        elif kind == "dismiss":
            self._dismiss(str(m["run_id"]))
            await self._send_unfinished(panel)
        elif kind == "stop" and self._panel is panel and self._run:
            self._run.cancel()
        elif kind == "start":
            if self._run and not self._run.done():
                raise ValueError("A run is already in progress.")
            if self.planner is None and not m.get("recheck"):
                raise ValueError("There is no NVIDIA key, so there is no model to plan with.")
            record = next((r for r in self._unfinished() if r["run_id"] == m.get("recheck")), None)
            if record:
                if "before" not in record:
                    raise ValueError("Too little was saved to check that action. Please look at the site yourself.")
                m |= {"request": record["request"], "record": record}
                if m.get("browser") != "tab":
                    m["url"] = record["url"]
                elif origin_of(m["url"]) != origin_of(record["url"]):
                    raise ValueError("Open the site that the action was sent to in this tab first.")
            if not str(m["request"]).strip():
                raise ValueError("Say what you want done first.")
            origin_of(m["url"])
            self._panel = panel
            self._run = asyncio.create_task(self._start(panel, m))
        else:
            await self._other(panel, m)

    async def _save_file(self, panel: Panel, name: str, data: bytes) -> None:
        self.downloads.mkdir(parents=True, exist_ok=True)
        path = self.downloads / name
        path.write_bytes(data)
        await panel.send({"type": "saved_file", "text": f"Saved as {path}"})

    async def _other(self, panel: Panel, m: dict) -> None:
        """Messages that only one of the two homes understands."""


    # --------------------------------------------------------------------- run

    async def _start(self, panel: Panel, m: dict) -> None:
        events: asyncio.Queue = asyncio.Queue()

        async def forward() -> None:
            while (event := await events.get()) is not None:
                if event["type"] == "report" and event.get("list"):
                    self._list = event["list"]
                    self._list_name = f"{re.sub(r'[^a-z0-9.-]', '', urlsplit(m['url']).hostname or 'list')} {datetime.now():%Y-%m-%d %H.%M}.csv"
                await panel.send(event)

        sender = asyncio.create_task(forward())
        emit = events.put_nowait
        confirmer = self._confirmer()
        driver: Driver | None = None
        task_id = f"task_{secrets.token_hex(4)}"  # for a run that never starts
        try:
            if m.get("browser") == "tab":
                driver = ExtensionDriver(self.downloads, panel.call, str(m.get("agent", "browser"))[:60], int(m["tab"]), m.get("firewall") is True)
                await driver.attach(m["url"])
            else:
                driver = await self._open(m, confirmer, emit)
            driver.live = m.get("live") is True
            run = await prepare(
                request=m["request"], portal_url=m["url"], driver=driver, planner=self.planner, confirmer=confirmer,
                vault=self.vault, folder=self.folder, on_event=emit,
                portal_api=self._report_to(), judge=self._shield,
            )
            await (run.recheck(m["record"]) if m.get("record") else run.run())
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
            asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(self._send_unfinished(panel)))
