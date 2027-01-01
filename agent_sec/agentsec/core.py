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
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

from .assistant import Leg, Route, Talk, origin_differs, route, typed_address
from .audit import receipt_page, receipts, safety
from .drivers.base import Driver, DriverError
from .drivers.extension import ExtensionDriver
from .journal import Journal
from .planner import Planner
from .request import take_login
from .runner import Run
from .site_run import SiteRun, prepare
from .vault import Vault, origin_of

CONFIRM_SECONDS = 240


def service(planner) -> str:
    """Who receives the text of the pages."""
    host = urlsplit(getattr(planner, "address", "")).hostname or ""
    return "" if not host else "the AI model on this computer" if host in ("127.0.0.1", "localhost", "::1") else "NVIDIA" if host.endswith(".nvidia.com") else host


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
        self._pause = False
        self._working: Run | None = None  # the run on one website that is going on
        self._shield = None
        self._list: list[list[str]] = []  # the entries of the last answer, to be saved as a file
        self._list_name = "list.csv"
        self._entries: list[dict] = []  # the action log of the last message, of all its websites
        self._talk = Talk()
        self._stopped = False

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
        elif kind == "save_log":
            if not self._entries:
                raise ValueError("There is no action log to save.")
            await self._save_file(panel, f"action log {datetime.now():%Y-%m-%d %H.%M}.jsonl", "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in self._entries).encode())
        elif kind == "dismiss":
            self._dismiss(str(m["run_id"]))
            await self._send_unfinished(panel)
        elif kind == "stop" and self._panel is panel and self._run:
            self._stopped = True
            self._run.cancel()
        elif kind in ("pause", "resume") and self._panel is panel:
            self._pause = kind == "pause"  # it may come before the work on the website has begun
            if self._working:
                self._working.pause() if self._pause else self._working.resume()
        elif kind == "save_receipts":
            if not (made := receipts(self._entries)):
                raise ValueError("Nothing was changed, so there is no receipt.")
            await self._save_file(panel, f"receipt {datetime.now():%Y-%m-%d %H.%M}.html", receipt_page(made, self._talk.said[-1:]).encode())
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
            if m.get("url"):
                origin_of(m["url"])
            self._panel, self._stopped, self._pause = panel, False, False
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
        self._entries = []
        events: asyncio.Queue = asyncio.Queue()

        async def forward() -> None:
            while (event := await events.get()) is not None:
                if event["type"] == "step":
                    self._entries.append(event["entry"])
                if event["type"] == "report" and self._entries:
                    event = {**event, "safety": safety(self._entries, service(self.planner)), "receipts": receipts(self._entries)}
                if event["type"] == "report" and event.get("list"):
                    self._list = event["list"]
                    self._list_name = f"{re.sub(r'[^a-z0-9.-]', '', urlsplit(m['url']).hostname or 'list')} {datetime.now():%Y-%m-%d %H.%M}.csv"
                await panel.send(event)

        sender = asyncio.create_task(forward())
        emit = events.put_nowait
        try:
            await self._work(panel, m, emit)
        except DriverError as e:
            emit(_ended(f"The browser could not be used: {e}."))
        except asyncio.CancelledError:
            emit(_ended("You stopped the run before it began."))
        except Exception as e:
            emit(_ended(f"The run could not start ({type(e).__name__})."))
        finally:
            events.put_nowait(None)
            await sender
            asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(self._send_unfinished(panel)))

    async def _work(self, panel: Panel, m: dict, emit: Callable[[dict], None]) -> None:
        if m.get("record"):
            await self._leg(panel, m, m["request"], emit)
            return
        if not m.get("follow"):
            self._talk = Talk()
        self._talk.said.append(str(m["request"]).strip())
        found = await route(self.planner, self._talk, m.get("url") or "", str(m.get("region") or ""))
        if found is None and m.get("follow"):
            self._talk.said.pop()
            raise DriverError("the AI model did not say how that goes on. Send it again, or write the whole task in one message")
        if found is None:
            url = typed_address(self._talk.said[-1])
            if not url and not m.get("url"):
                raise DriverError("I could not find out which website this needs, the AI model may be busy. Send it again, or add the website's address")
            found = Route(legs=[Leg(url if origin_differs(url, m.get("url") or "") else "", self._talk.said[-1], typed=True)])
        if found.say:
            emit({"type": "report", "report": {"task_id": "", "status": "answer", "summary": found.say}})
            return
        reports: list[dict] = []
        for n, leg in enumerate(found.legs):
            host = urlsplit(leg.url or m["url"]).netloc
            if any(r["report"]["status"] != "done" for r in reports) and any(x.changes for x in found.legs[n:]):
                reports.append(_ended("Not started, because the work before it was not finished.") | {"host": host})
                break
            if leg.needs_yes and not await self._may_open(leg):
                reports.append(_ended(f"You did not want {host} to be used. Tell me which website to use.") | {"host": host})
                break
            if forbidden(m, host):
                reports.append(_ended(_FORBIDDEN.format(host_name(host))) | {"host": host})
                break
            if leg.url:
                m = m | {"url": leg.url}
                if m.get("browser") == "tab":
                    m |= await panel.call("open", {"tab": m["tab"], "url": leg.url})
                    emit({"type": "opened", "host": urlsplit(m["url"]).netloc})
                    if forbidden(m, m["url"]):  # the address sent the browser on to another website
                        reports.append(_ended(_FORBIDDEN.format(host_name(m["url"]))) | {"host": host})
                        break
            if not leg.request:
                reports.append({"type": "report", "report": {"task_id": "", "status": "done", "summary": f"{host} is open. What should I do there?"}, "host": host})
                continue
            got: list[dict] = []
            await self._leg(panel, m, leg.request, lambda e: got.append(e) if e["type"] == "report" else emit(e))  # noqa: B023
            reports += [r | {"host": host, "named": self._talk.listed} for r in got[-1:]]
            if self._stopped:
                break
        emit(_joined(reports))

    async def _may_open(self, leg: Leg) -> bool:
        return await self.ask({
            "run_id": "", "step_id": "site", "action_hash": secrets.token_hex(16), "action_description": f"Use {urlsplit(leg.url).hostname} for this: {take_login(leg.request)[0]}",
            "warnings": ["I picked this address, you did not type it. Check that it is the website you mean."],
        })

    async def _leg(self, panel: Panel, m: dict, request: str, emit: Callable[[dict], None]) -> None:
        """One website's share of the work."""
        confirmer = self._confirmer()
        driver: Driver | None = None
        try:
            if m.get("browser") == "tab":
                driver = ExtensionDriver(self.downloads, panel.call, str(m.get("agent", "browser"))[:60], int(m["tab"]), m.get("firewall") is True)
                await driver.attach(m["url"])
            else:
                driver = await self._open(m, confirmer, emit)
            driver.live = m.get("live") is True
            record = m.get("record")
            run = await prepare(
                request=request, meaning=record.get("meaning") if record else None, portal_url=m["url"], driver=driver, planner=self.planner, confirmer=confirmer,
                vault=self.vault, folder=self.folder, on_event=emit, portal_api=self._report_to(), judge=self._shield,
            )
            if isinstance(run, SiteRun):
                limit = m.get("spend")
                run.gate.spend = float(limit) if isinstance(limit, (int, float)) and not isinstance(limit, bool) and limit >= 0 else None
                run.gate.look_only = m.get("look_only") is True
            run.waits = m.get("waits") is True and not m.get("look_only")
            self._working = run
            if self._pause:
                run.pause()
            report = await (run.recheck(record) if record else run.run())
            self._talk.listed = run.entries()
            self._talk.done += [t.text for t in run.goal.tasks if t.done] if run.goal.tasks and report["status"] != "done" else [request] * (report["status"] == "done")
        finally:
            self._working = None
            if driver is not None:
                await driver.close()


def host_name(address: str) -> str:
    """"https://www.Bank.com/login", "bank.com:443" and "bank.com" are the same website."""
    return re.sub(r"^www\.", "", (urlsplit(address if "//" in address else f"//{address}").hostname or "").lower())


_FORBIDDEN = "{} is on your list of websites that I must not work on, so I did nothing there. You can change that in Settings."


def forbidden(m: dict, address: str) -> bool:
    listed, host = m.get("never"), host_name(address)
    names = {host_name(str(x).strip()) for x in (listed if isinstance(listed, list) else [])[:200]} - {""}
    return any(host == n or host.endswith(f".{n}") for n in names)


def _ended(why: str) -> dict:
    return {"type": "report", "report": {"task_id": f"task_{secrets.token_hex(4)}", "status": "not_done", "summary": why}}


def _joined(reports: list[dict]) -> dict:
    """One report for work on several websites."""
    if len(reports) == 1:
        return reports[0]
    lists = [r for r in reports if r.get("list")]
    head = lists[0]["list"][0] if lists else []
    same = [r for r in lists if r["list"][0] == head]
    return {
        "type": "report", "portal": "", "timing": dict(sum((Counter(r.get("timing", {})) for r in reports), Counter())),
        "report": {"task_id": "", "status": "done" if all(r["report"]["status"] == "done" for r in reports) else "not_done", "summary": "\n\n".join(f"{r['host']}:\n{r['report']['summary']}" for r in reports)},
        "shown": "\n\n".join(f"{r['host']}:\n{r.get('shown') or r['report']['summary']}" for r in reports),
        "read_on": [x for r in reports for x in r.get("read_on", [])][:12],
        "list": [["Website", *head], *([r["host"], *row] for r in same for row in r["list"][1:])] if same else [],
    }
