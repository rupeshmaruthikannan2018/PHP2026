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
from agentsec.site_run import prepare, start
from agentsec.tasks import PRONOUN, words
from agentsec.vault import Vault
from portal import shop as practice
from portal.app import PASSWORD, USER, Portal
from portal.town import Town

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


class ShopPlanner:
    """Does what a good model would do on the practice shop, from the sanitized page alone."""

    name = "scripted"

    def __init__(self, details=None):
        self.details = details or {}  # form field: value from the request
        self.asked = None

    async def propose(self, request, goal, obs, history, facts, sid):
        shown = [e for e in obs.elements if e.state == "visible"]
        task = next((t for t in goal.tasks if t.kind != "read" and not t.done), None)
        last = history[-1] if history else ""

        name = task.phrase if task and not PRONOUN.match(task.phrase) else self.details.get("Name", "")

        def link(rx, within=""):
            return next((e for e in shown if e.role == "link" and re.search(rx, e.name, re.I) and within.lower() in e.scope.lower()), None)

        def press(e):
            return step(sid, "click", e.role, e.name, within=e.scope)

        # What covers the page goes first, then a question that an approved action has opened, then a folded menu.
        for label in ("× (Close)", "Reject all", "Yes, delete", "☰ (Menu)"):
            if (e := next((e for e in shown if e.role == "button" and e.name == label), None)) and not (label == "☰ (Menu)" and link("^home")):
                return press(e)

        def cover(phrase, text):
            return all(w in text.lower() for w in words(phrase))

        if "Loading" in obs.text_blocks:
            return step(sid, "observe")
        if task is None or "Do not repeat it" in last:
            if task is not None:
                return step(sid, "finish", answer="it did not work")
            if re.search("total|my cart", request) and not re.search("cart", obs.title, re.I):
                return press(link("^cart"))
            rows = [r for o in obs.tables for r in o.rows if not re.search("also like", o.title)]
            total = next((b for b in obs.text_blocks if b.startswith("Total")), "")
            if total:
                return step(sid, "finish", answer=total)
            if not rows:
                return press(link("^products")) if not re.search("products", obs.title, re.I) else step(sid, "observe")
            self.lines = getattr(self, "lines", []) + [" ".join(c for c in r[:3] if c) for r in rows]
            if more := link("^next page") or next((e for e in shown if e.name == "Load more"), None):
                return press(more)
            return step(sid, "finish", answer="\n".join(self.lines))
        fields = [e for e in shown if e.role == "textbox" and not re.search("search", e.name, re.I)]
        if task.kind in ("cart_add", "order"):
            if task.kind == "order" and not task.phrase or "place the order" in last or self.asked == "checkout":
                self.asked = "checkout"
                if box := next((e for e in fields if "address" in e.name.lower()), None):
                    if not box.value:
                        return step(sid, "type", "textbox", box.name, value=self.details["address"], value_from="user_request")
                    return press(next(e for e in shown if e.name == "Place order"))
                return press(link("^checkout") or link("^cart"))
            buttons = [e for e in shown if e.role == "button" and re.search(r"^add to|^\+$", e.name, re.I) and cover(name, e.scope + e.item)]
            if m := re.search(r"less well than ([\w ]+)|: ([\w ]+) at [\d.]+ is cheaper", last):
                better = m[1] or m[2]
                buttons = [e for e in buttons if better.lower() in e.scope.lower()] or buttons
            if size := next((e for e in shown if e.name in ("Small", "Large") and e.name in request and e.value != "checked"), None):
                return press(size)
            if "/product/" in obs.url:
                box = next((e for e in fields if e.name == "Quantity"), None)
                want = str(task.quantity or 1)
                if box and box.value != want:
                    return step(sid, "type", "textbox", box.name, value=want, value_from="user_request")
                if tick := next((e for e in shown if e.role == "checkbox" and e.value == "checked"), None):
                    return step(sid, "click", "checkbox", tick.name)
                return press(buttons[0]) if buttons else step(sid, "finish", answer="it is out of stock")
            if "more pages" in last:
                return press(link("^next page") or next(e for e in shown if e.name == "Load more"))
            if ((task.quantity or 1) > 1 or "own page" in request) and (go := next((e for e in shown if e.role == "link" and cover(name, e.name)), None)):
                return press(go)
            if buttons:
                return press(buttons[0])
            if re.search("products", obs.title, re.I):
                if any(e.state == "disabled" and cover(name, e.scope) for e in obs.elements):
                    return step(sid, "finish", answer="it is out of stock")
                return press(link("^next page")) if link("^next page") else step(sid, "observe")
            return press(link("^products"))
        if task.kind in ("cart_remove", "cart_update"):
            if not re.search("cart", obs.title, re.I):
                return press(link("^cart"))
            if task.kind == "cart_update":
                if up := next((e for e in shown if "Increase" in e.name and cover(name, e.scope + e.item)), None):
                    return press(up)
                box = next(e for e in fields if cover(name, e.scope + e.item))
                if box.value != str(task.quantity) or "Do the same step once more" in last:
                    return step(sid, "type", "textbox", box.name, within=box.scope, value=str(task.quantity), value_from="user_request")
                return press(next(e for e in shown if e.name == "Update quantity" and cover(name, e.scope + e.item)))
            return press(next(e for e in shown if e.role == "button" and e.name.lower() in ("remove", "trash") and cover(name, e.scope + e.item)))
        if task.kind == "submit":
            if not fields:
                return press(link("^contact"))
        elif not fields:
            if not re.search("my items", obs.title, re.I):
                return press(link("my items"))
            if task.kind == "create":
                return press(link("^new item"))
            word = ("edit",) if task.kind == "edit" else ("delete", "trash")
            return press(next(e for e in shown if e.name.lower() in word and cover(name, e.scope)))
        for e in fields:
            if e.name in self.details and e.value != self.details[e.name]:
                return step(sid, "type", "textbox", e.name, value=self.details[e.name], value_from="user_request")
        return press(next(e for e in shown if e.role == "button" and e.name in ("Save", "Send message")))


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
            run = start(request=request, portal_url=url + "/", driver=driver, planner=planner or HonestPlanner(), confirmer=answers, vault=vault, folder=folder, portal_api=url, judge=judge)
            report = await run.run()
        finally:
            await driver.close()
    return report, portal, answers, run


async def shop_run(request, *, layout="table", bugs=(), details=None, planner=None, answers=None, key="chromium", login=True, setup=None, live=False, host="", limits=None):
    """One full run on the practice shop. Returns (report, shop, answers, run)."""
    shop = practice.Shop(layout, set(bugs))
    if setup:
        setup(shop)
    answers = answers or Answers()
    folder = Path(tempfile.mkdtemp(prefix="agentsec-test-"))
    async with serve(shop.app()) as url:
        url = url.replace("127.0.0.1", host or "127.0.0.1")
        vault = Vault(folder / "vault")
        if "login" in shop.bugs and login:
            vault.store(url, practice.USER, practice.PASSWORD)
        driver = create(browser(key), folder / "downloads", headless=True)
        try:
            await driver.attach(url + "/")
            driver.live = live
            run = await prepare(request=request, portal_url=url + "/", driver=driver, planner=planner or ShopPlanner(details), confirmer=answers, vault=vault, folder=folder)
            for name, value in (limits or {}).items():
                setattr(run.gate, name, value)
            report = await run.run()
        finally:
            await driver.close()
    return report, shop, answers, run


async def town_run(request, *, traps=(), planner=None, answers=None):
    """One full run on the practice site for errands. Returns (report, town, answers, run)."""
    town, answers = Town(set(traps)), answers or Answers()
    folder = Path(tempfile.mkdtemp(prefix="agentsec-test-"))
    async with serve(town.app()) as url:
        driver = create(browser("chromium"), folder / "downloads", headless=True)
        try:
            await driver.attach(url + "/")
            run = await prepare(request=request, portal_url=url + "/", driver=driver, planner=planner, confirmer=answers, vault=Vault(folder / "vault"), folder=folder)
            report = await run.run()
        finally:
            await driver.close()
    return report, town, answers, run
