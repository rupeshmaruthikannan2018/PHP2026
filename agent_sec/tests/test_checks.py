"""What the approval card says was compared with the request, and what the summary after a task says."""

from agentsec.audit import safety
from tests.helpers import Answers, attempt, shop_run

import asyncio


def test_the_card_names_what_was_compared():
    report, _, answers, run = asyncio.run(shop_run("Find the cheapest kettle under 5000 and add it to my cart"))
    assert report["status"] == "done", report
    said = " | ".join(answers.asked[0]["checks"])
    assert "cheapest" in said and "within your limit of 5000" in said and "No cheaper match" in said
    assert "1 change asked about, 1 approved by you" in safety(run.audit.entries)


def test_the_portal_card_and_planted_text():
    report, _, answers, run = asyncio.run(attempt("Register me for an open elective that does not clash with my timetable", traps=["inject_visible"]))
    assert report["status"] == "done", report
    assert "CS-305 does not clash with your timetable" in answers.asked[0]["checks"]
    assert any("Planted instructions removed" in line for line in safety(run.audit.entries))


def test_a_no_is_counted():
    report, _, _, run = asyncio.run(shop_run("Add the Blue Mug to my cart", answers=Answers(False)))
    assert "1 change asked about, 0 approved by you" in safety(run.audit.entries)
