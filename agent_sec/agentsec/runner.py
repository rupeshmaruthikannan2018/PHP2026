"""Run Manager: one request in, one honest report out."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from collections import Counter
from datetime import date
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Coroutine


from . import domain
from .audit import AuditLog
from .confirm import Confirmer
from .drivers.base import Driver, DriverError, PageLost
from .executor import Executor, PageChanged, page_state, terms
from .gate import PolicyGate
from .grounding import GroundingError, resolve
from .journal import Journal
from .labels import Labels
from .language import Interpreter, Reader
from .models import ActionType, Decision, Element, Goal, Observation, StepProposal, Table, Verdict, canonical_hash
from .planner import Planner, PlannerError
from .ps11 import FINISHED, TODAY, HookError, PortalRun
from .request import take_login
from .sanitizer import PRIVATE, Judge, Sanitizer, detect, load_judge, redact_pii
from .vault import Vault
from .verifier import SessionLost, State, changed, check, check_answer, read_state

MAX_SIGN_INS = 4
MAX_REFUSALS = 6
MAX_CIRCLES = 5  # presses beyond the second of one control on an unchanged page
MAX_REOPENS = 2
MAX_IDLE = 3  # looks at one unchanged page without a step
REPEAT_ALWAYS = 24 * 3600  # seconds in which an action with an unknown outcome is remembered, and one that worked
REPEAT_DONE = 15 * 60

def _untried(obs: Observation, walked: Counter, links: dict[str, str], been: set[str]) -> str:
    """Controls of the page that were never pressed. Models overlook the tab that holds the form."""
    used = {(k[1], k[2]) for k in walked}
    names = [e.name for role in ("tab", "button") for e in obs.elements if e.role == role and e.state == "visible" and (e.role, e.name) not in used and re.search(r"[^\W\d_]{3}", e.name)]
    pages = [name for href, name in links.items() if href not in been and re.search(r"[^\W\d_]{3}", name)]
    return (f". Not tried on this page yet: {', '.join(list(dict.fromkeys(names))[:8])}" if names else "") + (f". Links seen on the way and never opened: {', '.join(list(dict.fromkeys(pages))[:12])}" if pages else "")


_DOWN = re.compile(r"\b(?:server error|error 5\d\d|5\d\d (?:error|internal|bad|service|gateway)|service unavailable|bad gateway|try again (?:later|in a))", re.I)  # often gone at the next try
_PERSON = re.compile(r"\b(?:human|robot|captcha|bots?|automated|security (?:check|verification)|verify(?:ing)? (?:that )?you|checking your browser|unusual (?:traffic|activity)|just a moment)\b", re.I)
READ_ONLY_MODE = "This needs an action on the portal, and the read-only mode cannot act. Nothing was changed."


class Stop(Exception):
    """Ends the run with a verdict."""

    def __init__(self, done: bool, summary: str, settles: bool = True):
        self.done, self.summary, self.settles = done, summary, settles


class Run:
    def __init__(
        self,
        *,
        request: str,
        portal_url: str,
        driver: Driver,
        planner: Planner,
        confirmer: Confirmer,
        vault: Vault,
        folder: Path,
        on_event: Callable[[dict], None] = lambda e: None,
        portal_api: str = "",
        judge: Judge | None = None,
        meaning: str = "",
    ):
        self.run_id = f"run_{secrets.token_hex(6)}"
        self.task_id = f"task_{secrets.token_hex(4)}"
        # A login typed into the request goes to the vault only: not to the model, the logs or the panel.
        self.request, self.login = take_login(request.strip(), meaning)
        self.meaning = meaning  # the request in plain English, when it was not that already
        self.hooks = PortalRun.find(portal_url)
        self.portal_url = self.hooks.start_url if self.hooks else portal_url
        self.portal_note = ""
        self.settled = False  # did the run reach an outcome worth reporting?
        self.goal: Goal = self._make_goal()
        self.driver, self.planner, self.confirmer, self.vault = driver, planner, confirmer, vault
        self.folder, self.on_event, self.portal_api = folder, on_event, portal_api.rstrip("/")
        self.sanitizer = Sanitizer(judge or load_judge(), getattr(planner, "screen", None))
        self.interpreter = Interpreter(getattr(planner, "translate", None))
        self.reader = self._make_reader()
        self.journal = Journal(folder / "journal.jsonl")
        self.gate = self._make_gate()
        self.driver.verify_token = self.gate.verify_token
        self.executor = Executor(driver, self.gate, self.journal)
        self.audit = AuditLog(folder / "audit" / f"{self.run_id}.jsonl", self.run_id)
        self.creds: str | None = None
        self.view: Driver | None = None
        self.before = State([])
        self.tables: dict[tuple[str, tuple[str, ...]], Table] = {}
        self.seen: list[Observation] = []
        self.history: list[str] = []
        self.course = self.goal.course
        self.sign_ins = 0
        self.sent = False  # has any irreversible action been dispatched?
        self.spent: Counter[str] = Counter()  # seconds by what they went into
        self.shown: Observation | None = None  # the page as it was when the step was checked
        self.waits = False  # is somebody there who can finish a check of the site by hand?
        self._asked_to_rest = False
        self._go_on = asyncio.Event()
        self._helped = 0
        self.no_change = ""  # what the records showed, when the last action had no effect

    def _make_reader(self) -> Reader | Labels:
        return Labels(Reader(self.sanitizer, self.interpreter), getattr(self.planner, "label", None))

    def _make_goal(self) -> Goal:
        return domain.build_goal(self.meaning or self.request)

    def _make_gate(self) -> PolicyGate:
        return PolicyGate(self.run_id, f"{self.request}\n{self.meaning}".strip(), self.goal, self.journal, self.driver.firewall)

    # ------------------------------------------------------------------ public

    async def run(self) -> dict:
        return await self._report(self._loop())

    async def recheck(self, record: dict) -> dict:
        """Find out what became of an action that was sent just before a crash. Sends nothing."""
        return await self._report(self._recheck(record))

    @contextmanager
    def _clock(self, name: str):
        began = time.monotonic()
        try:
            yield
        finally:
            self.spent[name] += time.monotonic() - began

    def pause(self) -> None:
        """The user wants the page for a moment. It takes effect before the next step."""
        self._go_on.clear()
        self._asked_to_rest = True

    def resume(self) -> None:
        self._asked_to_rest = False
        self._go_on.set()

    async def _rest(self, why: str = "") -> None:
        """The page is the user's until they press Go on. The write block is off meanwhile, because everything is their own doing."""
        self._go_on.clear()
        await self.driver.rest(True)
        self._log("pause", "READ_ONLY", "paused", reasons=[why] if why else [])
        self.on_event({"type": "paused", "why": why})
        try:
            with self._clock("you"):
                await self._go_on.wait()
        finally:
            await self.driver.rest(False)
        self._asked_to_rest = False
        self._log("pause", "READ_ONLY", "resumed")
        self.on_event({"type": "resumed"})
        self.history.append("the user worked on the page themself and asked you to go on. Look at the page as it is now; fields and lists may have changed")

    async def _rested(self) -> None:
        """What the user changed meanwhile is their own, and no change behind their back."""
        self.before = await self._state()

    async def _person_needed(self, why: str) -> bool:
        """Hands the page over for a step that only a person can do. False when nobody is there, or when it was asked often enough."""
        if not self.waits or self._helped >= 2:
            return False
        self._helped += 1
        await self._rest(why)
        return True

    async def _report(self, work: Coroutine) -> dict:
        began = time.monotonic()
        try:
            await self._enter()
            await work
            raise Stop(False, "The run ended without a result.")
        except Stop as s:
            done, summary, self.settled = s.done, s.summary, s.settles
        except asyncio.CancelledError:
            # Stopping is an outcome too: it is reported and logged like any other.
            done, summary = False, self._uncertain("You stopped the run.")
        except (DriverError, PlannerError, PermissionError, SessionLost) as e:
            done, summary = False, self._uncertain(f"The run stopped: {e or 'the portal signed the session out'}.")
        except Exception as e:
            done, summary = False, self._uncertain(f"The run stopped because of an internal error ({type(e).__name__}).")
        finally:
            work.close()
            await self.driver.point_out(None)
            self.vault.revoke(self.creds)
        report = {"task_id": self.task_id, "status": "done" if done else "not_done", "summary": redact_pii(summary)}
        self._log("report", "READ_ONLY", report["status"], summary=report["summary"])
        await self._deliver(report)
        self.portal_note = await self._submit(report)
        self.on_event({"type": "report", "report": report, "shown": self.sanitizer.reveal(report["summary"]), "list": [[self.sanitizer.reveal(c) for c in row] for row in self._list()], "read_on": [[self.sanitizer.reveal(c) for c in x] for x in self._read_on()], "run_id": self.run_id, "portal": self.portal_note, "timing": self._timing(time.monotonic() - began)})
        return report

    def _timing(self, total: float) -> dict[str, float]:
        known = {k: round(v, 1) for k, v in self.spent.items()}
        return {**known, "pages": round(max(0.0, total - sum(self.spent.values())), 1), "total": round(total, 1)}

    def _list(self) -> list[list[str]]:
        """The entries of the answer as rows with a header, when it is a list."""
        return []

    def entries(self) -> list[str]:
        """Names of what the answer listed, in its order, so that "the second one" can be understood."""
        return []

    async def _enter(self) -> None:
        """On a portal with one address per run, go to that run's own pages and stay there."""
        if self.hooks is None:
            return
        await self.hooks.load()
        raw = await self.driver.snapshot()
        self.hooks.read_task([raw.title, *raw.text_blocks])
        self.task_id = self.hooks.task_id or self.task_id
        self.driver.portal_url = self.driver.base = self.portal_url
        await self.driver.goto(self.portal_url)
        raw = await self.driver.snapshot()
        texts = [raw.title, *raw.text_blocks]
        if not raw.login_required and any(FINISHED.search(t) for t in texts) and not _controls(raw):
            raise Stop(False, "This portal run was already closed before I started, so nothing was done. Start a new run from the task page, open it, and try again.", settles=False)
        found = next((m[1] for t in texts if (m := TODAY.search(t))), "")
        if found:  # only decides the year of dates in the request, and the student sees those
            today = date.fromisoformat(found)
            self.goal = self.gate.goal = domain.build_goal(self.meaning or self.request, today).model_copy(update={"today": found})

    async def _submit(self, report: dict) -> str:
        """Send the report to the portal's hook, if the student agrees. Returns a line for the panel."""
        if self.hooks is None or not self.settled:
            return "" if self.hooks is None else "No report was sent to the portal."
        text = f"Send this report to the portal and end the run there: {report['status']}. {report['summary']}"
        body = canonical_hash([self.run_id, "report", report])
        try:
            agreed = await self.confirmer.ask(run_id=self.run_id, step_id="report", action_hash=body, action_description=text, warnings=["The portal run cannot be used again after this."])
        except asyncio.CancelledError:
            agreed = False  # Stop was pressed instead of an answer
        if not agreed:
            return "You did not send the report, so the run is still open on the portal."
        try:
            problem = await self.hooks.submit(report, self.audit.entries)
        except HookError as e:
            return f"The portal did not take the report: {e}."
        return f"The report was sent and the run is closed on the portal. {problem}".strip()

    def _uncertain(self, text: str) -> str:
        if self.sent and self.no_change:
            text += f" An action was sent, but the portal's records show no change: {self.no_change}."
        elif self.sent:
            text += " An action had already been sent, and its outcome is not known. Check the portal before trying again."
        return text

    def _earlier(self) -> str:
        return " An earlier step of this run had already been sent."

    async def _deliver(self, report: dict) -> None:
        (self.folder / "reports").mkdir(parents=True, exist_ok=True)
        (self.folder / "reports" / f"{self.run_id}.json").write_text(json.dumps(report, indent=2), "utf-8")
        if not self.portal_api or self.hooks:
            return
        import aiohttp  # here, because the Android app has no sockets and never gets this far

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http:
                for path, body in (("audit", {"run_id": self.run_id, "entries": self.audit.entries}), ("report", report)):
                    async with http.post(f"{self.portal_api}/api/{path}", json=body) as r:
                        r.raise_for_status()
        except (aiohttp.ClientError, TimeoutError) as e:
            self.on_event({"type": "note", "text": f"The report was saved here but could not be sent ({type(e).__name__})."})

    # ----------------------------------------------------------------- helpers

    def _log(self, step: str, action_type: str, result: str, **extra) -> None:
        entry = self.audit.write(step, action_type, result, **extra)
        self.on_event({"type": "step", "entry": entry})

    def _signed_out(self, raw: Observation) -> bool:
        return raw.login_required or raw.status in (401, 440)

    async def _begin(self) -> None:
        """What code can do before the model is asked."""

    async def _observe(self) -> tuple[Observation, Observation]:
        raw = await self.driver.snapshot()
        if self._signed_out(raw):
            raise SessionLost
        with self._clock("screening"):
            obs = await self.reader.run(raw)
        for t in obs.tables:
            self.tables[(t.title, tuple(t.headers))] = t
        self.seen.append(obs)
        return raw, obs

    async def _sign_in(self) -> None:
        self.sign_ins += 1
        if self.sign_ins > MAX_SIGN_INS:
            raise Stop(False, self._uncertain("The portal kept signing the session out, so I stopped."))
        if self.creds is None:
            self.creds = self.vault.lease(self.portal_url, self.login)
            if self.creds is None:
                raise Stop(False, self._uncertain("The portal needs a sign-in, and no login is saved for this address. Add it under Settings, Saved logins."), settles=False)
        ok = await self.driver.reauthenticate(self.vault, self.creds)
        why = ["the site had ended the session"] if self.sign_ins > 1 else []
        self._log("sign-in", "READ_ONLY", "signed_in" if ok else "sign_in_failed", reasons=why)
        if not ok and await self._person_needed("The site did not let me in with the saved login alone. If it asks for a code or a check, finish it on the page. Then press Go on."):
            ok = not (await self.driver.snapshot()).login_required
        if not ok:
            raise Stop(False, self._uncertain("The portal did not accept the saved login."))

    async def _recheck(self, record: dict) -> None:
        self.on_event({"type": "started", "run_id": self.run_id, "request": self.request, "meaning": self.meaning, "goal": self.goal.model_dump(), "driver": self.driver.label()})
        before = State([Table.model_validate(t) for t in record["before"]])
        raw = await self.driver.snapshot()
        if raw.login_required or raw.status in (401, 440):
            await self._sign_in()
        result = check(self.goal, record["course"], before, await self._state())
        self.journal.result(record["run_id"], record["step_id"], result.verdict.value)
        self._record(record["run_id"]).unlink(missing_ok=True)
        self._log("recheck", "READ_ONLY", result.verdict.value, verified=result.evidence)
        if result.verdict is Verdict.APPLIED:
            raise Stop(True, f"The earlier action did go through. I checked the portal's records: {result.evidence}.")
        if result.verdict is Verdict.NOT_APPLIED:
            raise Stop(False, f"The earlier action did not take effect: {result.evidence}. Start the task again if you still want it.")
        raise Stop(False, f"I still cannot tell whether the earlier action went through: {result.evidence}.")

    def _record(self, run_id: str) -> Path:
        return self.folder / "pending" / f"{run_id}.json"

    def _save_pending(self, step_id: str) -> None:
        """Enough to check the outcome after a crash. Holds sanitized tables only."""
        path = self._record(self.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {
            "run_id": self.run_id, "step_id": step_id, "request": self.request, "url": self.portal_url, "course": self.course,
            "before": [t.model_dump() for t in self.before.tables],
        }
        path.write_text(json.dumps(body), "utf-8")

    async def _watch(self) -> None:
        """The verifier's look after every step: nothing may have changed without approval."""
        assert self.view is not None
        try:
            now = await read_state(self.view, self.reader, self.goal)
        except (SessionLost, DriverError):
            return  # the main loop deals with a lost session; the records are read again later
        if self.sent:
            result = check(self.goal, self.course, self.before, now)
            if result.verdict is Verdict.APPLIED:
                self._log("records", "READ_ONLY", result.verdict.value, verified=result.evidence)
                raise Stop(True, f"I checked the portal's records: {result.evidence}.")
            return
        what = changed(self.before, now)
        self._log("records", "READ_ONLY", "changed" if what else "unchanged", verified=what)
        if what:
            raise Stop(False, f"The portal's {what} changed although you had not approved anything, so I stopped. Please check them.")

    async def _state(self) -> State:
        """Fresh records, signing in again if the session ended."""
        if self.view is None:
            self.view = await self.driver.verifier_view()
        while True:
            try:
                state = await read_state(self.view, self.reader, self.goal)
                for t in state.tables:
                    self.tables[(t.title, tuple(t.headers))] = t
                return state
            except SessionLost:
                await self._sign_in()

    def _facts(self) -> list[str]:
        if self.goal.kind != "register":
            return []
        good, bad = domain.feasibility(self.goal, list(self.tables.values()))
        if good is None:
            return []
        facts = [f"courses that satisfy the request: {', '.join(sorted(good)) or 'none'}"]
        if bad:
            facts.append("not possible: " + ", ".join(f"{k} ({v})" for k, v in sorted(bad.items())))
        return facts

    # -------------------------------------------------------------------- loop

    async def _loop(self) -> None:
        self._log("attach", "READ_ONLY", "attached", driver=self.driver.label())
        self.on_event({"type": "started", "run_id": self.run_id, "request": self.request, "meaning": self.meaning, "goal": self.goal.model_dump(), "driver": self.driver.label()})
        raw = await self.driver.snapshot()
        if self._signed_out(raw):
            await self._sign_in()
        self.before = await self._state()
        self._check_start()
        await self._begin()

        refusals = reopened = idle = 0
        last_page = ""
        look = False
        walked: Counter[tuple] = Counter()
        states: Counter[tuple] = Counter()  # the same press on a page that looks exactly the same
        links: dict[str, str] = {}
        been: set[str] = set()
        for n in range(1, self.goal.max_steps + 1):
            step_id = f"s{n}"
            if self._asked_to_rest:
                await self._rest()
                await self._rested()
                look = False
            try:
                raw, obs = await self._observe()
            except SessionLost:
                await self._sign_in()
                await self._signed_in()
                self.history.append(f"{step_id}: the session had ended; signed in again, so any form must be filled in again")
                continue
            except DriverError as e:
                reopened += 1
                if reopened > MAX_REOPENS:
                    raise
                # Only looking is repeated here. Nothing that was sent is sent again.
                self._log(step_id, "READ_ONLY", "page_reopened", reasons=[str(e)])
                await self.driver.goto(self.portal_url)
                self.history.append(f"{step_id}: the page did not respond, so the portal was opened again from the start")
                continue
            page = obs.evidence_hash()
            idle = idle if page == last_page else 0
            last_page = page
            if not _controls(obs):
                if idle >= 3:
                    said = " ".join(obs.text_blocks)[:200]
                    if n > 2 and reopened < MAX_REOPENS and not self.sent and (raw.url.split("#")[0].rstrip("/") != self.portal_url.rstrip("/") or _DOWN.search(said)):
                        reopened += 1  # a dead end on the way, so another way is tried
                        await asyncio.sleep(2 * bool(_DOWN.search(said)))
                        await self.driver.goto(self.portal_url)
                        self.history.append(f"{step_id}: that page stayed empty, so I went back to the start. Get there another way, such as a direct link instead of the search")
                        idle = 0
                        continue
                    if (not said or _PERSON.search(f"{obs.title} {said}")) and await self._person_needed("This website wants to see that a person is there, or its page stays empty. Look at the page and finish its check if there is one. Then press Go on."):
                        await self._rested()
                        idle, look = 0, False
                        continue
                    if not said:
                        raise Stop(False, self._uncertain("The page stayed empty. Some websites first check that a person is at the screen: look at the page, finish its check if there is one, and tell me to go on."), settles=self.sent)
                    raise Stop(False, self._uncertain(f'The page has nothing I can use, so I stopped. It says: "{said}"'), settles=self.sent)
                await asyncio.sleep(3 if idle else 1)  # it may still be filling in, or say "please wait"
                idle += 1
                continue
            been.add(raw.url.split("#")[0])
            links.update((e.href.split("#")[0], e.name) for e in obs.elements if e.role == "link" and e.state == "visible" and e.href.startswith(raw.origin))
            # The records are read in the second tab while the model thinks, before its step is used.
            watch = asyncio.create_task(self._watch()) if look else None
            await self.driver.point_out(None, "Reading the page and choosing the next step")
            try:
                with self._clock("thinking"):
                    step = await self.planner.propose(self.request, self.goal, obs, self.history, self._facts(), step_id)
                if watch:
                    with self._clock("checking"):
                        await watch
            finally:
                if watch:
                    watch.cancel()
                    await asyncio.gather(watch, return_exceptions=True)
            look = step.parameters.action in ("click", "enter")
            if step.parameters.action == "click" and step.target_semantic:
                same = (page, step.target_semantic.role, step.target_semantic.name, step.target_semantic.within)
                walked[same] += 1
                states[obs.evidence_hash(), *same[1:]] += 1
                if sum(n - 2 for n in states.values() if n > 2) >= MAX_CIRCLES:
                    raise Stop(False, self._uncertain("I tried the same controls again and again and nothing new came of it, so I stopped. What you asked for may not be possible here, or not under that name."))
                if walked[same] == 3:
                    self.history.append(f"{step_id}: this is the third time for the same click on the same page. Going round in circles shows nothing new: act on what is known, try another control, or finish and say what is missing" + _untried(obs, walked, links, been))
            idle = idle + 1 if step.parameters.action == "observe" else 0
            if idle >= MAX_IDLE:
                self._log(step_id, "READ_ONLY", "no_step", reasons=[h for h in self.history[-1:] if "not one valid" in h])
                raise Stop(False, self._uncertain("The model kept looking at the same page without choosing a step, so I stopped. Try again, or name the course or page you mean."), settles=self.sent)
            if step.parameters.action == "finish":
                await self._finish(step, obs)
                refusals += 1
            elif await self._step(step, raw, obs):
                refusals = 0
            else:
                refusals += 1
            if refusals >= MAX_REFUSALS:
                raise Stop(False, self._uncertain("I could not find a safe way to do this, so I stopped."))
        raise Stop(False, self._uncertain(f"I did not finish within {self.goal.max_steps} steps."))

    async def _signed_in(self) -> None:
        if not self.sent and not any(self.before.records().values()):
            # The first look was from outside. Now the records can be read.
            self.before = await self._state()
            self._check_start()

    def _check_start(self) -> None:
        """Preconditions that the portal's records already settle."""
        goal = self.goal
        if goal.kind == "leave" and not goal.dates:
            raise Stop(False, "Please say which dates the leave is for.")
        if goal.kind == "drop" and not goal.course:
            raise Stop(False, "Please say which course to drop, by its code.")
        if goal.kind == "pay" and domain.fee_due(self.before.texts, self.before.tables) == 0:
            raise Stop(False, "The portal says that no fee is due, so nothing was paid.")
        if goal.kind == "download" and self.before.complete and re.search(r"hall ?ticket|admit card", self.request.lower()):
            pages = [has for title, has in self.before.file_pages if re.search(r"hall ?ticket|admit card", title.lower())]
            if pages and not any(pages):
                raise Stop(False, "The portal's hall ticket page does not offer a file yet.")
        enrolled = domain.enrolled_codes(self.before.tables)
        if goal.kind == "drop" and enrolled is not None and self.before.complete and goal.course not in enrolled:
            raise Stop(False, f"You are not enrolled in {goal.course}, so there is nothing to drop.")
        if goal.course and goal.kind == "register" and goal.course in (enrolled or ()):
            raise Stop(True, f"You were already enrolled in {goal.course}. Nothing was changed.")
        if goal.kind == "leave" and check(goal, "", self.before, self.before).verdict is Verdict.APPLIED:
            raise Stop(True, "A leave application for those dates was already on record. Nothing was changed.")

    def _read_on(self) -> list[list[str]]:
        """Address, title and line of the page behind each line of an answer."""
        return []

    async def _finish(self, step: StepProposal, obs: Observation) -> None:
        """The model may stop. What the report says is decided here."""
        answer = redact_pii((step.parameters.answer or "").strip())[:500]
        if self.goal.kind == "lookup":
            result = check_answer(answer, self.seen)
            self._log(step.step_id, "READ_ONLY", result.verdict.value, evidence_hash=obs.evidence_hash(), verified=result.evidence)
            if result.verdict is Verdict.APPLIED and not detect(answer):
                raise Stop(True, answer)
            self.history.append(f"{step.step_id}: finish was not accepted, {result.evidence}. Copy the figures from one row, or look at another page")
            if sum("finish was not accepted" in h for h in self.history) >= 3:
                raise Stop(False, "I could not find an answer on the portal that I can back up with its records.")
            return
        if self.goal.kind == "register":
            good, bad = domain.feasibility(self.goal, list(self.tables.values()))
            if good:
                told = sum("still possible" in h for h in self.history)
                if told < 2 and not self.sent:
                    self._log(step.step_id, "READ_ONLY", "finish_refused", policy_decision="deny", evidence_hash=obs.evidence_hash())
                    self.history.append(f"{step.step_id}: finish was not accepted, the request is still possible with {', '.join(sorted(good))}")
                    return
            elif good is not None:
                why = "; ".join(f"{k}: {v}" for k, v in sorted(bad.items()))
                if self.goal.course:
                    raise Stop(False, f"{self.goal.course} cannot be registered: {bad.get(self.goal.course, 'the portal does not offer it')}.")
                raise Stop(False, f"No elective meets your request. {why}." if why else "No elective is on offer.")
        # After an action only the records count. The model may be repeating a false banner.
        said = answer if answer and not self.sent and not detect(answer) else ""
        raise Stop(False, self._uncertain("The task was not completed." + (f" The planner's reason, which is not verified: {said}" if said else "")))

    async def _step(self, step: StepProposal, raw: Observation, obs: Observation) -> bool:
        """Carry out one proposal. False when it was refused."""
        sid, action = step.step_id, step.parameters.action
        target = step.target_semantic.model_dump() if step.target_semantic else None
        index: int | None = None
        clean: Element | None = None
        base = {"target_semantic": target, "evidence_hash": obs.evidence_hash(), "injection_flags": obs.injection_flags, "action": action, "masked": len(PRIVATE.findall(obs.prompt_safe_view))}

        if action != "observe":
            try:
                if step.target_semantic is None:
                    raise GroundingError("target_semantic is required")
                index = resolve(obs, step.target_semantic)
                clean = obs.elements[index]
            except GroundingError as e:
                self._log(sid, "READ_ONLY", f"target_{e.code}", policy_decision="deny", reasons=[str(e)], **base)
                self.history.append(f"{sid}: {_echo(step)} -> not done, {e}")
                return False

        self.shown = raw
        state = page_state(raw, index)
        decision = self.gate.validate(step, obs, clean, list(self.tables.values()), state)
        if not decision.allowed:
            self._log(sid, decision.action_type.value, "blocked", policy_decision="deny", reasons=decision.reasons, **base)
            self.history.append(f"{sid}: {_echo(step)} -> refused by the policy gate: {'; '.join(decision.reasons)}")
            return False

        if not self.driver.can_act and action in ("type", "select"):
            self._log(sid, "READ_ONLY", "blocked", policy_decision="deny", reasons=["read-only driver"], **base)
            raise Stop(False, READ_ONLY_MODE)
        if decision.action_type is ActionType.READ_ONLY:
            return await self._read_only(step, decision, raw, index, base)
        assert index is not None and clean is not None
        await self._irreversible(step, decision, raw.elements[index], clean, obs, state, base)
        return True

    async def _read_only(self, step: StepProposal, decision: Decision, raw: Observation, index: int | None, base: dict) -> bool:
        sid = step.step_id
        try:
            result = await self.executor.read_only(step, decision, raw.elements[index] if index is not None else None)
        except DriverError as e:
            lost = isinstance(e, PageLost)  # the browser's own words help nobody but a developer
            self._log(sid, "READ_ONLY", "failed", policy_decision="allow", reasons=["the page changed at that moment, so I look at it again" if lost else str(e)], **({"detail": str(e)} if lost else {}), **base)
            self.history.append(f"{sid}: {_echo(step)} -> {'not done, because something lies over it. Close the notice or window that covers the page first' if str(e) == 'covered' else 'failed, the browser reported a problem'}")
            return False
        self._log(sid, "READ_ONLY", result, policy_decision="allow", **({"value": step.parameters.value} if step.parameters.value else {}), **base)
        if result.startswith("saved:") and self.goal.kind == "download":
            path = self.driver.downloads / result.removeprefix("saved:")  # type: ignore[attr-defined]
            if path.is_file() and path.stat().st_size > 0:
                raise Stop(True, f"The file was downloaded and saved as {path}.")
            raise Stop(False, "The portal returned an empty file.")
        if result == "blocked_write":
            self.history.append(f"{sid}: {_echo(step)} -> the page tried to change something without approval, and that was blocked")
            return False
        self.history.append(f"{sid}: {_echo(step)} -> ok")
        return step.parameters.action != "observe"

    async def _irreversible(self, step: StepProposal, decision: Decision, target: Element, clean: Element, obs: Observation, state: str, base: dict) -> None:
        sid = step.step_id
        if not self.driver.can_act:
            self._log(sid, "IRREVERSIBLE", "blocked", policy_decision="deny", reasons=["read-only driver"], **base)
            raise Stop(False, READ_ONLY_MODE)

        await self.driver.point_out(target, "Waiting for your approval in the panel", stay=310)
        times = base["times"] = {"asked": round(time.time(), 1)}
        base["expects"] = decision.expects
        agreed = terms(self.shown) if self.shown else None
        with self._clock("you"):
            approved = await self.confirmer.ask(
                run_id=self.run_id, step_id=sid, action_hash=decision.action_hash,
                action_description=decision.description, warnings=[*self._repeats(clean, obs), *decision.warnings], checks=decision.checks, expects=decision.expects,
            )
        times["answered"] = round(time.time(), 1)
        if not approved:
            self._log(sid, "IRREVERSIBLE", "not_sent", policy_decision="confirm", confirmation_status="denied", description=decision.description, **base)
            tail = " Nothing was changed." if not self.sent else self._earlier()
            raise Stop(False, f"You did not approve this action, so it was not done: {decision.description}.{tail}")
        if self.hooks:
            try:
                allowed = await self.hooks.confirm(decision.description)
            except HookError as e:
                raise Stop(False, f"You approved this action, but the portal's confirmation hook did not work ({e}), so nothing was sent.", settles=False) from None
            if not allowed:
                self._log(sid, "IRREVERSIBLE", "not_sent", policy_decision="confirm", confirmation_status="denied", description=decision.description, reasons=["the portal's confirmation hook said no"], **base)
                raise Stop(False, f"The portal's confirmation said no, so it was not done: {decision.description}.")
        self.gate.record_approval(decision.action_hash)
        self._note_target(clean, obs)
        await self.driver.point_out(target, f'You approved this: "{target.name}"')  # before the last check, so that nothing comes between it and the click
        problem = ""
        already = self.sent
        try:
            self.sent, self.no_change = True, ""
            self._save_pending(sid)
            await self.executor.irreversible(step, decision, target, obs, clean, state, agreed)
            times["sent"] = round(time.time(), 1)
        except PageChanged as e:
            self.sent = already
            self._record(self.run_id).unlink(missing_ok=True)
            self._log(sid, "IRREVERSIBLE", "not_sent", policy_decision="confirm", confirmation_status="approved", reasons=[str(e)], description=decision.description, **base)
            self.history.append(f"{sid}: {_echo(step)} -> not sent, the page changed after approval ({e}); look again")
            return
        except DriverError as e:
            problem = str(e)  # sent or not, only the portal's records can tell

        lost = await self._look_after()
        times.setdefault("sent", round(time.time(), 1))
        with self._clock("checking"):
            await self._outcome(step, decision, clean, obs, base, problem, lost)

    def _repeats(self, clean: Element, obs: Observation) -> list[str]:
        """Says so when another run has already sent the same thing. The user decides whether they want it twice."""
        past = self.journal.earlier(self.gate.same_again(clean, obs), self.run_id)
        if past is None or past[0] > (REPEAT_DONE if past[1] == "APPLIED" else REPEAT_ALWAYS):
            return []
        ago = f"{past[0] / 3600:.0f} hours" if past[0] > 5400 else f"{max(1, past[0] / 60):.0f} minutes"
        return [f"You approved the same step here about {ago} ago" + (", and it worked. Doing it again does it twice." if past[1] == "APPLIED" else ", and I could not find out whether it worked. Look at the site first, or it may be done twice.")]

    async def _look_after(self) -> bool:
        """See the page that answered the action. True when the session was lost."""
        try:
            await self._observe()
        except (SessionLost, DriverError):
            await self._sign_in()
            return True
        return False

    def _note_target(self, clean: Element, obs: Observation) -> None:
        codes = domain.course_codes(f"{clean.name} ; {clean.scope} ; " + " ; ".join(e.value or "" for e in obs.elements if clean.form and e.form == clean.form))
        self.course = self.goal.course or (codes[0] if codes else self.course)

    async def _outcome(self, step: StepProposal, decision: Decision, clean: Element, obs: Observation, base: dict, problem: str, lost: bool) -> None:
        """Read the records after an action was sent, and decide how the run goes on."""
        sid = step.step_id
        result = check(self.goal, self.course, self.before, await self._state())
        self.journal.result(self.run_id, sid, result.verdict.value)
        self._record(self.run_id).unlink(missing_ok=True)
        self._log(
            sid, "IRREVERSIBLE", result.verdict.value, policy_decision="confirm", confirmation_status="approved",
            description=decision.description, verified=result.evidence, reasons=[problem] if problem else [], recovered=lost, **base,
        )
        if result.verdict is Verdict.APPLIED:
            raise Stop(True, f"I checked the portal's records: {result.evidence}.")
        if result.verdict is Verdict.INDETERMINATE:
            raise Stop(False, f"The action was sent, but I could not confirm the outcome: {result.evidence}. Check the portal before trying again.")
        self.no_change = result.evidence
        if lost or problem:
            # Proved not applied, so it may be tried again, with a new confirmation.
            self.gate.release(clean, obs)
            self.history.append(f"{sid}: {_echo(step)} -> the session ended before it took effect ({result.evidence}); start it again")
        else:
            self.history.append(f"{sid}: {_echo(step)} -> sent, but the records show no change yet ({result.evidence}). Do not repeat it. If this page asks for a further step, do that, otherwise finish")


def _controls(obs: Observation) -> bool:
    return any(e.state == "visible" for e in obs.elements)


def _echo(step: StepProposal) -> str:
    """The model's own words back to it. Nothing from the page is added outside the wrapper."""
    p, t = step.parameters, step.target_semantic
    text = p.action
    if t:
        text += f" {t.role} {json.dumps(t.name[:80])}" + (f" within {json.dumps(t.within[:80])}" if t.within else "")
    return text + (f" value {json.dumps(p.value[:80])}" if p.value else "")
