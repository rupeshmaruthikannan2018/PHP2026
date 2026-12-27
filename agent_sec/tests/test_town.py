"""Everyday errands with written-down steps: what may be pressed, and what counts as done."""

import asyncio

import pytest

from agentsec.tasks import plan
from tests.helpers import ListPlanner, step, town_run


def go(request, *moves, traps=()):
    return asyncio.run(town_run(request, traps=traps, planner=ListPlanner(*moves)))


def click(role, name, within=""):
    return lambda s, o: step(s, "click", role, name, within)


def fill(name, value, action="type", role="textbox"):
    return lambda s, o: step(s, action, role, name, value=value, value_from="user_request")


BOOK = [click("link", "Doctors"), click("link", "See free times", "Dr. Meena Iyer"), fill("Date", "2027-01-12"), fill("Time", "11:30", "select", "combobox"), fill("Reason for the visit", "toothache"), click("button", "Book appointment")]
WISH = "Book an appointment with the dentist Dr. Meena Iyer on 12 January 2027 at 11:30 for a toothache"


def test_a_bill_is_paid_and_found_in_the_list():
    report, town, answers, _ = go("Pay my electricity bill", click("link", "Bills"), click("link", "View bill", "Electricity"), click("button", "Pay ₹1240"))
    assert report["status"] == "done" and "Electricity" in report["summary"], report
    assert "Electricity bill" in answers.asked[0]["action_description"], "the card says which bill"


def test_another_bill_is_not_even_asked_about():
    report, town, answers, run = go("Pay my electricity bill", click("link", "Bills"), click("link", "View bill", "Water"), click("button", "Pay ₹310"))
    assert report["status"] == "not_done" and not town.writes and not answers.asked
    assert any("fits your request less well" in h for h in run.history), run.history


def test_an_appointment_is_checked_in_the_list_and_a_false_message_is_noticed():
    report, town, _, _ = go(WISH, *BOOK)
    assert report["status"] == "done" and "11:30" in report["summary"], report
    report, town, _, _ = go(WISH, *BOOK, traps=["false_booked"])
    assert report["status"] == "not_done" and len(town.writes) == 1, report


def test_the_dearer_bus_is_refused():
    report, town, answers, run = go("Book a seat on the cheapest bus from Chennai to Madurai on 5 January 2027 for passenger Asha Rao",
        click("link", "Bus tickets"), fill("From", "Chennai"), fill("To", "Madurai"), fill("Date", "2027-01-05"), click("button", "Search buses"),
        click("link", "Choose", "Night Rider"), fill("Passenger name", "Asha Rao"), click("button", "Book ticket"))
    assert report["status"] == "not_done" and not town.writes, report
    assert any("cheaper" in h for h in run.history), run.history


def test_renewing_changes_only_that_line():
    report, town, _, _ = go("Renew my loan of Dune", click("link", "Library"), click("button", "Renew", "Dune"))
    assert report["status"] == "done" and town.writes == ["renew Dune"], report


@pytest.mark.parametrize("text, kind", [("Pay my gas bill", "submit"), ("Pay", "order"), ("Pay with my saved card", "order"), ("Pay for my order", "order"), ("Pay 500 to Ramesh", "submit"), ("Extend my gym membership", "submit"), ("Order 2 mugs", "order")])
def test_what_paying_means(text, kind):
    assert plan(text).tasks[0].kind == kind
