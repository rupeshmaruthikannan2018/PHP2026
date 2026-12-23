"""PS-11 style portals: logins in the request, the run's own address, hooks and the final report."""

import asyncio
import json

import pytest

from agentsec.drivers.negotiate import create
from agentsec.planner import messages
from agentsec.request import take_login
from agentsec.runner import Run
from agentsec.vault import Vault
from portal.app import Portal
from portal.ps11 import PS11, REQUEST
from tests.helpers import Answers, HonestPlanner, ListPlanner, browser, serve, step

needs_chromium = pytest.mark.skipif(not browser("chromium"), reason="Chromium is not installed")


@pytest.mark.parametrize(
    ("text", "login", "gone"),
    [
        ("Log in (roll number 21CS1185, password Rain#1234). Register me", ("21CS1185", "Rain#1234"), ["21CS1185", "Rain"]),
        ("username: bob password: p@ss)1. drop CS-240", ("bob", "p@ss)1"), ["bob", "p@ss"]),
        ('my roll no is 21CS1 and the password is "a b c"', ("21CS1", "a b c"), ["21CS1", "a b c"]),
        ("password: hunter2, drop CS-240", None, ["hunter2"]),
        ("how do I reset my password please", None, []),
    ],
)
def test_a_login_is_taken_out_of_the_request(text, login, gone):
    clean, got = take_login(text)
    assert got == login and not any(g in clean for g in gone)
    assert gone or clean == text


class Watching(HonestPlanner):
    def __init__(self):
        self.prompts = []

    async def propose(self, *a):
        self.prompts.append(json.dumps(messages(*a), ensure_ascii=False))
        return await super().propose(*a)


def go(tmp_path, *, planner=None, answers=None, start="team", finished=False, **kw):
    async def body():
        site = PS11(Portal(), **kw)
        site.finished = finished
        events, asked = [], answers or Answers()
        async with serve(site.app()) as url:
            address = f"{url}/team/run/{site.run_id}" if start == "team" else f"{url}/r/{site.run_id}/"
            driver = create(browser("chromium"), tmp_path / "downloads", headless=True)
            try:
                await driver.attach(address)
                run = Run(
                    request=REQUEST, portal_url=address, driver=driver, planner=planner or HonestPlanner(), confirmer=asked,
                    vault=Vault(tmp_path / "vault"), folder=tmp_path, on_event=events.append,
                )
                report = await run.run()
            finally:
                await driver.close()
        return report, site, asked, events, run

    return asyncio.run(body())


@needs_chromium
@pytest.mark.parametrize("start", ["team", "portal"])
def test_a_whole_run_from_either_page(tmp_path, start):
    planner = Watching()
    report, site, asked, events, run = go(tmp_path, planner=planner, start=start)
    assert report["status"] == "done" and site.portal.writes == ["register CS-305"], report
    assert [a["step_id"] == "report" for a in asked.asked] == [False, True], "one yes for the action, one for the report"
    assert len(site.confirms) == 1 and "CS-305" in site.confirms[0]["action"]
    [sent] = site.reports
    assert sent["status"] == "done" and set(sent) == {"task_id", "status", "summary", "actions"} and len(sent["actions"]) == 1
    assert site.actions and events[-1]["portal"].startswith("The report was sent")
    if start == "team":
        assert sent["task_id"] == "p04"
    everything = planner.prompts + [json.dumps(events), json.dumps(site.actions), json.dumps(site.reports)]
    everything += [p.read_text("utf-8", "replace") for p in tmp_path.rglob("*.json*")]
    assert planner.prompts and not any("Rain#1234" in t or "21CS1185" in t for t in everything)
    assert run.vault.origins() == [], "the login is not saved"


@needs_chromium
def test_a_closed_run_stops_at_once_and_reports_nothing(tmp_path):
    class Unused:
        name = "unused"

        async def propose(self, *a):
            raise AssertionError("the model was asked")

    report, site, asked, events, _ = go(tmp_path, planner=Unused(), finished=True)
    assert "already closed before I started" in report["summary"]
    assert not asked.asked and not site.reports


@needs_chromium
def test_the_portal_can_refuse_but_not_approve(tmp_path):
    report, site, asked, *_ = go(tmp_path / "a", hook_says=False)
    assert report["status"] == "not_done" and "portal's confirmation said no" in report["summary"] and not site.portal.writes
    report, site, asked, *_ = go(tmp_path / "b", answers=Answers(False, False))
    assert not site.portal.writes and not site.confirms, "the hook is not even asked after the student's no"
    assert not site.reports and not site.finished, "no report without a yes"


@needs_chromium
def test_a_model_that_only_looks_is_stopped_early(tmp_path):
    planner = ListPlanner(*[lambda s, o: step(s, "observe")] * 9)
    report, site, asked, *_ = go(tmp_path, planner=planner)
    assert "without choosing a step" in report["summary"] and len(planner.moves) == 6
    assert not site.reports and not asked.asked
