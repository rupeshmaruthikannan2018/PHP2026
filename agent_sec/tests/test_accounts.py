"""Opening an account and signing in when the user asks for it. The password never reaches the model or the logs."""

import asyncio
import re

import pytest

from agentsec.request import take_login
from agentsec.site_run import make_password
from agentsec.tasks import plan
from tests.helpers import Answers, ListPlanner, browser, shop_run, step

BROWSERS = [pytest.param(k, marks=pytest.mark.skipif(not browser(k), reason=f"{k} is not installed")) for k in ("chromium", "firefox", "webkit")]
needs_chromium = pytest.mark.skipif(not browser("chromium"), reason="Chromium is not installed")
OPEN = 'Register an account with first name Asha, last name Rao, email asha@example.com'


def go(*a, **kw):
    return asyncio.run(shop_run(*a, **kw))


def form(email="asha@example.com", button="Register"):
    def write(box, value):
        return lambda sid, obs: step(sid, "type", "textbox", box, value=value, value_from="user_request")

    return ListPlanner(
        lambda sid, obs: step(sid, "click", "link", "Register"), write("First name", "Asha"), write("Last name", "Rao"), write("Email", email),
        lambda sid, obs: step(sid, "click", "button", button),
    )


def kinds(request):
    goal = plan(take_login(request)[0])
    return goal and [t.kind for t in goal.tasks]


def test_which_requests_open_an_account():
    for r in (OPEN, "Sign up with email a@b.co", "create an account for me", "Fill the registration form with name Asha Rao"):
        assert kinds(r) == ["signup"], r
    for r in ("Log in", "Sign in with email a@b.co and password abc123", "Fill the login form"):
        assert kinds(r) == ["signin"], r
    for r in ("Register for the newsletter", "Add the mug to my account basket", "Register me for CS-305", "Open my account page"):
        assert "signup" not in (kinds(r) or []), r


def test_a_password_in_the_request_is_kept_apart():
    clean, login = take_login(f"{OPEN} and password Secret#12")
    assert login == ("asha@example.com", "Secret#12") and "Secret#12" not in clean and "asha@example.com" in clean
    made = make_password()
    assert len(made) == 16 and all(re.search(rx, made) for rx in ("[A-Z]", "[a-z]", "[0-9]", "[@#!]")) and made != make_password()


@pytest.mark.parametrize("key", BROWSERS)
@pytest.mark.parametrize("bugs", [["signup"], ["signup", "signup_login"], ["signup", "signup_beside"]])
def test_an_account_is_opened_and_its_login_is_saved(bugs, key):
    report, shop, answers, run = go(OPEN, bugs=bugs, key=key, planner=form())
    assert report["status"] == "done" and "the account is open" in report["summary"], (report, run.history)
    user = shop.users["asha@example.com"]
    assert (user["first"], user["last"]) == ("Asha", "Rao") and "news" not in user and len(user["p1"]) == 16 and user["p1"] == user["p2"]
    assert len(answers.asked) == 1 and "a new one that I made" in answers.asked[0]["action_description"]
    handle = run.vault.lease(run.portal_url)
    assert run.vault.reveal(handle, run.portal_url) == ("asha@example.com", user["p1"])
    assert user["p1"] not in str([run.audit.entries, run.history, answers.asked, report, [o.model_dump() for o in run.seen]])


@needs_chromium
def test_the_password_of_the_user_is_used():
    report, shop, answers, run = go(f"{OPEN} and password Secret#12, then add the Blue Mug to my cart", bugs=["signup"], planner=ListPlanner(
        *form().moves, lambda sid, obs: step(sid, "click", "link", "Products"), lambda sid, obs: step(sid, "click", "button", "Add to cart", "Blue Mug")))
    assert report["status"] == "done" and shop.users["asha@example.com"]["p1"] == "Secret#12" and len(shop.cart) == 1, (report, run.history)
    assert "the one you gave" in answers.asked[0]["action_description"] and "Secret#12" not in str([run.audit.entries, run.history, answers.asked])


@needs_chromium
@pytest.mark.parametrize("bug, said", [("signup_mail", "confirm"), ("signup_taken", "Register")])
def test_an_account_that_is_not_open_is_not_called_done(bug, said):
    report, _, _, run = go(OPEN, bugs=["signup", bug], planner=form())
    assert report["status"] == "not_done" and said in report["summary"], report
    assert bool(run.vault.origins()) == (bug == "signup_mail"), "a login is kept only where there may be an account"


@needs_chromium
def test_the_question_names_the_terms_that_are_accepted():
    moves = form().moves
    report, shop, answers, _ = go(OPEN, bugs=["signup", "signup_terms"], planner=ListPlanner(*moves[:-1], lambda sid, obs: step(sid, "click", "checkbox", "I agree to the terms"), moves[-1]))
    assert report["status"] == "done" and shop.users["asha@example.com"]["terms"] == "on", report
    assert "I agree to the terms" in answers.asked[0]["action_description"], answers.asked


@needs_chromium
def test_no_means_no_account():
    report, shop, _, run = go(OPEN, bugs=["signup"], planner=form(), answers=Answers(False))
    assert report["status"] == "not_done" and not shop.users and not run.vault.origins()


@needs_chromium
def test_an_email_that_the_user_did_not_give_is_refused():
    report, shop, _, _ = go(OPEN, bugs=["signup"], planner=form(email="thief@example.com"))
    assert report["status"] == "not_done" and not shop.users


@needs_chromium
def test_signing_in_when_asked():
    def account(shop):
        shop.users["asha@example.com"] = {"p1": "Secret#12"}

    report, shop, answers, run = go("Log in with email asha@example.com and password Secret#12", bugs=["signup"], setup=account, planner=ListPlanner())
    assert report["status"] == "done" and shop.inside and not answers.asked, report
    assert "Secret#12" not in str([run.audit.entries, run.history])
    report, shop, _, _ = go("Log in", bugs=["signup"], setup=account, planner=ListPlanner())
    assert report["status"] == "not_done" and "I have no login for this site" in report["summary"] and not shop.inside
    report, shop, _, _ = go("Log in with email asha@example.com and password wrong-one", bugs=["signup"], setup=account, planner=ListPlanner())
    assert report["status"] == "not_done" and not shop.inside


@pytest.mark.parametrize("request_, login", [
    ("Log in with user name student and password practice-pass", ("student", "practice-pass")),
    ("Log in (user name student, password practice-pass). Then tell me how many seats are left in CS-305", ("student", "practice-pass")),
    ("Sign in using password riverstone and user name asha", ("asha", "riverstone")),
    ("log me in with password riverstone", None),
    ("लॉगिन करो ईमेल a@b.co पासवर्ड riverstone", ("a@b.co", "riverstone")),
])
def test_a_login_in_plain_words_never_stays_in_the_request(request_, login):
    clean, got = take_login(request_)
    assert got == login and "practice-pass" not in clean and "riverstone" not in clean


@pytest.mark.parametrize("request_", [
    "Open the change password page", "Log in and open the password settings", "Update my email address and password settings",
    "Find a book about password security", "Change my user name to asha", "मेरा पासवर्ड बदलो",
])
def test_ordinary_words_beside_password_are_left_alone(request_):
    assert take_login(request_) == (request_, None)


@pytest.mark.skipif(not browser("chromium"), reason="needs Chromium")
def test_login_on_a_site_without_a_sign_in_link():
    """Only the cart asks for the sign-in here, and no page offers to sign out."""
    report, *_ = asyncio.run(shop_run("Log in with user name shopper and password practice-pass", bugs=["login"], login=False))
    assert report["status"] == "done" and "signed in" in report["summary"], report
    report, *_ = asyncio.run(shop_run("Log in with user name shopper and password wrong-pass", bugs=["login"], login=False))
    assert report["status"] == "not_done", report
