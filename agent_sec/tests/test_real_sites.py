"""Ways in which ordinary websites are built, each of which once stopped the agent. The practice shop imitates them."""

import asyncio
from types import SimpleNamespace

import pytest

from agentsec.drivers.base import Firewall, only_asks
from agentsec.models import Element, Observation, Table
from agentsec.site_run import SiteRun
from agentsec.vault import Vault, twins
from tests.helpers import Answers, ListPlanner, browser, shop_run, step

BROWSERS = [pytest.param(k, marks=pytest.mark.skipif(not browser(k), reason=f"{k} is not installed")) for k in ("chromium", "firefox", "webkit")]
needs_chromium = pytest.mark.skipif(not browser("chromium"), reason="Chromium is not installed")
MUG = "Add the Blue Mug to my cart"
CHEAP = "Find the cheapest kettle and add it to my cart"
CREATE = 'Create an item called "Clay Pot" with price 250 and stock 10'
DELETE = "Delete the Old Bicycle from my items"


def go(*a, **kw):
    return asyncio.run(shop_run(*a, **kw))


def cart(shop):
    return {x["name"]: x["qty"] for x in shop.cart.values()}


def mine(shop):
    return [x["name"] for x in shop.items.values() if x["mine"]]


# ------------------------------------------------------------- "Are you sure?"


@pytest.mark.parametrize("key", BROWSERS)
def test_an_approval_also_answers_are_you_sure(key):
    report, shop, answers, run = go(DELETE, bugs=["confirm"], key=key)
    assert report["status"] == "done", report
    assert mine(shop) == ["Wooden Chair"] and len(answers.asked) == 1
    assert any("Are you sure?" in str(e.get("reasons")) for e in run.audit.entries)


@needs_chromium
def test_a_dialog_that_speaks_of_more_is_answered_with_no():
    report, shop, _, _ = go(DELETE, bugs=["confirm_all"])
    assert report["status"] == "not_done" and not shop.writes and len(mine(shop)) == 2


def test_dialogs_outside_an_approval_are_cancelled():
    net = Firewall()
    assert net.answers("alert", "Saved") and not net.answers("confirm", "Delete it?") and net.blocked == ["DIALOG Delete it?"]
    net.writes_open, net.about = True, "Delete"
    assert net.answers("confirm", "Delete it and all its photos?") and not net.answers("confirm", "Delete your account?") and not net.answers("prompt", "Why?")
    assert not net.answers("confirm", "Subscribe to Premium for ₹999?")
    net.about = "Place order"
    assert net.answers("confirm", "Order now for ₹999?")
    net.about = "Empty cart"
    assert net.answers("confirm", "Remove all items?")


# --------------------------------------------------- parts that were not seen


@pytest.mark.parametrize("key", BROWSERS)
@pytest.mark.parametrize("style", ["components", "frame", "blocks"])
def test_components_frames_and_plain_blocks(style, key):
    report, shop, answers, _ = go(MUG, layout="tiles", bugs=[style], key=key)
    assert report["status"] == "done", report
    assert cart(shop) == {"Blue Mug": 1} and len(answers.asked) == 1 and "Blue Mug" in answers.asked[0]["action_description"]


@needs_chromium
def test_buttons_and_menus_that_are_only_pictures():
    report, shop, answers, _ = go(DELETE, bugs=["icons"], planner=ListPlanner(
        lambda sid, obs: step(sid, "click", "link", "items"),
        lambda sid, obs: step(sid, "click", "button", "trash", "Old Bicycle"),
    ))
    assert report["status"] == "done", report
    assert mine(shop) == ["Wooden Chair"]


@pytest.mark.parametrize("key", BROWSERS[:2])  # without a write block, WebKit has to ask about every unnamed control
def test_a_form_without_form_fields(key):
    said = "user_request"
    report, shop, answers, _ = go(f'{CREATE} and condition "Used"', bugs=["widgets"], key=key, planner=ListPlanner(
        lambda sid, obs: step(sid, "click", "link", "Sell: my items"),
        lambda sid, obs: step(sid, "click", "link", "New item"),
        lambda sid, obs: step(sid, "type", "textbox", "Name", value="Clay Pot", value_from=said),
        lambda sid, obs: step(sid, "type", "textbox", "Price", value="250", value_from=said),
        lambda sid, obs: step(sid, "type", "textbox", "Stock", value="10", value_from=said),
        lambda sid, obs: step(sid, "click", "combobox", "Condition"),
        lambda sid, obs: step(sid, "click", "menuitem", "Used"),
        lambda sid, obs: step(sid, "click", "button", "Save"),
    ))
    assert report["status"] == "done", report
    made = [x for x in shop.items.values() if x["name"] == "Clay Pot"]
    assert [(x["price"], x["stock"], x["condition"]) for x in made] == [(250, 10, "Used")] and len(answers.asked) == 1


# ------------------------------------------------------------- lists that grow


@pytest.mark.parametrize("key", BROWSERS)
def test_a_list_that_grows_while_scrolling(key):
    report, shop, answers, _ = go("List all the products", layout="tiles", bugs=["endless"], key=key)
    assert report["status"] == "done" and not answers.asked
    assert all(x["name"] in report["summary"] for x in shop.items.values()), report


@needs_chromium
def test_load_more_is_pressed_before_the_cheapest_is_chosen():
    report, shop, _, _ = go(CHEAP, layout="tiles", bugs=["more_button"])
    assert report["status"] == "done", report
    assert len(cart(shop)) == 1 and "Kettle" in next(iter(cart(shop)))


# ------------------------------------------------------ pages that load by POST


@needs_chromium
def test_the_user_decides_whether_a_page_may_load_its_list_by_post():
    report, shop, answers, _ = go("List all the products", layout="tiles", bugs=["post_list"])
    assert report["status"] == "done", report
    assert len(answers.asked) == 1 and "/api/catalogue/search" in answers.asked[0]["action_description"]
    assert shop.loads and not shop.writes and "Old Bicycle" in report["summary"]


@needs_chromium
def test_no_means_the_page_sends_nothing():
    report, shop, answers, _ = go("List all the products", layout="tiles", bugs=["post_list"], answers=Answers(default=False))
    assert report["status"] == "not_done" and len(answers.asked) == 1 and not shop.loads


@needs_chromium
def test_graphql_queries_pass_and_mutations_do_not():
    report, shop, answers, _ = go("List all the products", layout="tiles", bugs=["graphql_list"])
    assert report["status"] == "done" and not answers.asked and shop.loads
    assert only_asks('{"query": "query A { a }"}') and only_asks('[{"query": "{ a }"}]')
    for body in ('{"query": "mutation { drop }"}', '{"query": "query A { a } mutation B { b }"}', '{"id": "abc"}', "", "[]", '[{"query": "{ a }"}, {}]'):
        assert not only_asks(body), body


@needs_chromium
def test_visit_counters_are_no_sign_of_a_change():
    report, shop, answers, run = go(MUG, bugs=["tracker"])
    assert report["status"] == "done", report
    assert len(answers.asked) == 1 and not any(e["result"] == "blocked_write" for e in run.audit.entries)


# ------------------------------------------------------- answers to questions


def test_answers_that_real_sites_back_up(tmp_path):
    """On crates.io the name is the heading and the version stands alone. On pub.dev one entry holds both."""
    def problem(question, answer, title, lines, rows=()):
        run = object.__new__(SiteRun)
        run.gate = SimpleNamespace(unread=set(), known={})
        run.refused_finish = 1
        run.seen = [Observation(url="https://x.example/", title=title, text_blocks=lines, tables=[Table(title="Results", headers=["entry", "details"], rows=[list(r) for r in rows])])]
        return run._check_answer(answer, question)

    crate = ("What is the newest version of the crate serde?", "serde - crates.io: Rust Package Registry", ["v1.0.230", "A generic framework"])
    assert not problem(crate[0], "The newest version of the crate serde is v1.0.230.", *crate[1:]) and not problem(crate[0], "It is 1.0.230", *crate[1:])
    assert problem(crate[0], "The newest version of the crate serde is 1.0.231.", *crate[1:])
    found = [("http", "http 8.48k likes 1.7.0"), ("dio", "dio 7k likes 5.4.0")]
    ask = "What is the latest version of the package http?"
    assert not problem(ask, "The latest version of the package http is 1.7.0.", "Search", [], found) and not problem(ask, "http 8.48k likes 1.7.0", "Search", [], found)
    assert problem(ask, "The latest version of the package http is 5.4.0.", "Search", [], found), "that is another package"
    linked = object.__new__(SiteRun)
    linked.gate, linked.refused_finish = SimpleNamespace(unread=set(), known={}), 1
    linked.seen = [Observation(url="https://x.example/", title="Results", elements=[Element(role="link", name="1.7.0", item="http", scope="http"), Element(role="link", name="9.9.9", scope="http", state="hidden")])]
    assert not linked._check_answer("The latest version of the package http is 1.7.0.", ask) and linked._check_answer("The latest version of the package http is 9.9.9.", ask)
    mugs = [("Red Mug", "Red Mug ₹219"), ("Blue Mug", "Blue Mug ₹199")]
    assert not problem("List all the products with their prices", "Red Mug ₹219\nBlue Mug ₹199", "Shop", [], mugs) and problem("List all the products with their prices", "Red Mug ₹199", "Shop", [], mugs[1:])
    assert problem("What does the titanium flask cost?", "The titanium flask costs 899", "Shop", [], [("Steel Kettle", "Steel Kettle ₹899")])
    assert problem("What does the titanium flask cost?", "899", "Shop", [], [("Steel Kettle", "Steel Kettle ₹899")])


# ----------------------------------------------------------- related addresses


@needs_chromium
def test_a_site_that_moves_to_www_and_saves_at_api():
    report, shop, answers, run = go(MUG, bugs=["www", "api"], host="shop.localhost")
    assert report["status"] == "done", report
    assert cart(shop) == {"Blue Mug": 1} and run.driver.origin.startswith("http://www.shop.localhost")


def test_which_addresses_belong_together(tmp_path):
    assert twins("http://shop.com", "https://www.shop.com") and twins("https://www.shop.com", "https://shop.com")
    assert not twins("https://shop.com", "http://shop.com") and not twins("https://shop.com", "https://api.shop.com") and not twins("https://shop.com", "https://shop.com.evil.org")
    net = Firewall()
    net.origin, net.writes_open = "https://www.shop.com", True
    assert net.allows("POST", "https://api.shop.com/cart", False) and net.allows("POST", "https://shop.com/cart", True)
    for url, page in (("https://evil.org/x", False), ("https://notshop.com/x", False), ("http://api.shop.com/x", False), ("https://api.shop.com/x", True)):
        assert not net.allows("POST", url, page), url
    assert not net.allows("GET", "https://api.shop.com/", True), "pages stay on the site itself"
    net.writes_open = False
    assert not net.allows("POST", "https://api.shop.com/cart", False)
    vault = Vault(tmp_path)
    vault.store("https://shop.com", "me", "secret")
    handle = vault.lease("https://www.shop.com/cart")
    assert vault.reveal(handle, "https://www.shop.com") == ("me", "secret")
    with pytest.raises(PermissionError):
        vault.reveal(handle, "https://api.shop.com")
