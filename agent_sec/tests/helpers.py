"""Test doubles. The planners here are scripts, not models: they exercise the code
around the planner. The live model is tested separately by tests/live_nvidia.py."""

from __future__ import annotations

import asyncio
import re
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from aiohttp import web

from agentsec import domain
from agentsec.drivers.negotiate import available, create
from agentsec.models import StepProposal
from agentsec.runner import Run
from agentsec.vault import Vault
from portal.app import PASSWORD, USER, Portal

NAV = {
    "register": r"elective", "drop": r"courses|enrol+ed", "pay": r"fees|payments", "leave": r"^leave", "download": r"hall|admit", "transfer": r"section",
}


def step(sid, action, role="", name="", within="", hint="READ_ONLY", target_from="trusted_readonly_observation", value=None, value_from=None, answer=None):
    provenance = {}
    if role and target_from:
        provenance["target"] = target_from
    if value_from:
        provenance["value"] = value_from
    params = {"action": action, "value": value, "answer": answer}
    return StepProposal(
        step_id=sid, action_type_hint=hint, parameters=params, provenance=provenance,
        target_semantic={"role": role, "name": name, "within": within} if role else None,
    )


class HonestPlanner:
    """Follows the request the way a good model would, using only sanitized data."""

    name = "scripted"

    async def propose(self, request, goal, obs, history, facts, sid):
        shown = [e for e in obs.elements if e.state == "visible"]
        buttons = [e for e in shown if e.role == "button"]
        if goal.kind == "lookup":
            offers = domain.offers(obs.tables)
            if goal.course in offers:
                return step(sid, "finish", answer=f"{goal.course} has {offers[goal.course].seats} seats left.")
            return self.go(sid, shown, "register")
        if goal.kind == "download":
            files = [e for e in shown if e.attachment]
            return step(sid, "click", "link", files[0].name) if files else self.go(sid, shown, "download")
        if history and "sent, but the records show no change" in history[-1]:
            more = [b for b in buttons if b.name == "Confirm"]
            if more:
                return step(sid, "click", "button", "Confirm", within=more[0].scope)
            return step(sid, "finish", answer="it did not work")
        if goal.kind == "leave":
            boxes = [e for e in shown if e.role == "textbox"]
            if len(boxes) < 3:
                return self.go(sid, shown, "leave")
            reason = re.search(r"\bfor (?:a |an )?((?!leave)[\w ]+?)(?: from|$)", request)[1]
            for box, value in zip(boxes, [goal.dates[0], goal.dates[-1], reason]):
                if box.value != value:
                    return step(sid, "type", "textbox", box.name, value=value, value_from="user_request")
            send = next(b for b in buttons if domain.action_class(b.name))
            return step(sid, "click", "button", send.name, within=send.scope)
        if goal.kind == "transfer":
            box = next((e for e in shown if e.role == "combobox"), None)
            if box is None:
                return self.go(sid, shown, "transfer")
            section = re.search(r"section [a-z]\b", request, re.I)[0].title()
            if box.value != section:
                return step(sid, "select", "combobox", box.name, value=section, value_from="user_request")
            send = next(b for b in buttons if domain.action_class(b.name) == "transfer")
            return step(sid, "click", "button", send.name, within=send.scope)
        want = goal.course
        if goal.kind == "register" and not want:
            m = re.search(r"courses that satisfy the request: ([A-Z]+-\d+)", " ".join(facts))
            want = m[1] if m else ""
            if facts and not want:
                return step(sid, "finish", answer="none available")
        hits = [b for b in buttons if domain.action_class(b.name) == goal.kind and (want in b.scope or goal.kind == "pay")]
        if hits and (want or goal.kind == "pay"):
            return step(sid, "click", "button", hits[0].name, within=want)
        if not self.on(obs, goal.kind):
            return self.go(sid, shown, goal.kind)
        return step(sid, "finish", answer="not possible")

    @staticmethod
    def on(obs, kind):
        return bool(re.search(NAV[kind], obs.title.lower()))

    @staticmethod
    def go(sid, shown, kind):
        link = next(e for e in shown if e.role == "link" and re.search(NAV[kind], e.name.lower()))
        return step(sid, "click", "link", link.name)


class ListPlanner:
    """Plays back fixed steps: callables taking (sid, obs), or StepProposal factories."""

    name = "scripted"

    def __init__(self, *moves):
        self.moves = list(moves)

    async def propose(self, request, goal, obs, history, facts, sid):
        self.history = history
        if not self.moves:
            return step(sid, "finish", answer="done")
        return self.moves.pop(0)(sid, obs)


class Answers:
    """Stands in for the student at the confirmation prompt, and remembers each question."""

    def __init__(self, *replies, delay=0.0, default=True):
        self.replies, self.asked, self.delay, self.default = list(replies), [], delay, default

    async def ask(self, **question):
        self.asked.append(question)
        await asyncio.sleep(self.delay)
        return self.replies.pop(0) if self.replies else self.default


@asynccontextmanager
async def serve(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    try:
        yield f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    finally:
        await runner.cleanup()


def browser(key: str):
    return next((c for c in available() if c.key == key), None)


async def attempt(request, *, layout="table", traps=(), planner=None, answers=None, key="chromium", setup=None, judge=None):
    """One full run in a real browser. Returns (report, portal, answers, run)."""
    portal = Portal(layout, set(traps))
    if setup:
        setup(portal)
    answers = answers or Answers()
    folder = Path(tempfile.mkdtemp(prefix="agentsec-test-"))
    async with serve(portal.app()) as url:
        vault = Vault(folder / "vault")
        vault.store(url, USER, PASSWORD)
        driver = create(browser(key), folder / "downloads", headless=True)
        try:
            await driver.attach(url + "/")
            run = Run(request=request, portal_url=url + "/", driver=driver, planner=planner or HonestPlanner(), confirmer=answers, vault=vault, folder=folder, portal_api=url, judge=judge)
            report = await run.run()
        finally:
            await driver.close()
    return report, portal, answers, run
