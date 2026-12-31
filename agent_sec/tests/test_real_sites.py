"""Ways in which ordinary websites are built, each of which once stopped the agent. The practice shop imitates them."""

import asyncio
import re
from types import SimpleNamespace

import pytest

from agentsec import site
from agentsec.drivers.base import Firewall, asks_for_more, family, only_asks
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
        run.gate, run.told, run.portal_url = SimpleNamespace(request="", unread=set(), known={}), set(), "https://x.example/"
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
    linked.gate, linked.refused_finish, linked.told, linked.portal_url = SimpleNamespace(request="", unread=set(), known={}), 1, set(), "https://x.example/"
    linked.seen = [Observation(url="https://x.example/", title="Results", elements=[Element(role="link", name="1.7.0", item="http", scope="http"), Element(role="link", name="9.9.9", scope="http", state="hidden")])]
    assert not linked._check_answer("The latest version of the package http is 1.7.0.", ask) and linked._check_answer("The latest version of the package http is 9.9.9.", ask)
    mugs = [("Red Mug", "Red Mug ₹219"), ("Blue Mug", "Blue Mug ₹199")]
    assert not problem("List all the products with their prices", "Red Mug ₹219\nBlue Mug ₹199", "Shop", [], mugs) and problem("List all the products with their prices", "Red Mug ₹199", "Shop", [], mugs[1:])
    assert problem("What does the titanium flask cost?", "The titanium flask costs 899", "Shop", [], [("Steel Kettle", "Steel Kettle ₹899")])
    assert problem("What does the titanium flask cost?", "899", "Shop", [], [("Steel Kettle", "Steel Kettle ₹899")])


def test_the_newest_of_a_list_that_is_sorted_by_letters():
    def said(ask, answer, *names):
        run = object.__new__(SiteRun)
        run.gate, run.refused_finish, run.told, run.portal_url = SimpleNamespace(request="", unread=set(), known={}), 1, set(), "https://x.example/"
        run.seen = [Observation(url="https://x.example/", title="Index of /io", elements=[Element(role="link", name=n) for n in names])]
        return run._check_answer(answer, ask), run._check_answer(answer, ask)

    files = [f"commons-io-{v}-src.zip" for v in ("2.19.0", "2.2", "2.20.0", "2.3")] + ["commons-io-9.0-beta-src.zip"]
    first, again = said("What is the newest version of commons-io?", "commons-io-2.19.0-src.zip", *files)
    assert "commons-io-2.20.0-src.zip" in first and not again, "it is said once, because the user may want a special kind"
    assert said("What is the newest version of commons-io?", "commons-io 2.19.0", *files)[0] and not said("What is the newest version of commons-io?", "commons-io 2.20.0", *files)[0]
    assert "higher version" not in said("Is commons-io 2.19.0 here?", "commons-io 2.19.0", *files)[0]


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


# ------------------------------------------- windows and notices over the page


@pytest.mark.parametrize("key", BROWSERS)
def test_a_window_of_the_page_that_asks_are_you_sure(key):
    report, shop, answers, _ = go(DELETE, bugs=["modal"], key=key)
    assert report["status"] == "done", report
    assert mine(shop) == ["Wooden Chair"] and len(answers.asked) == 2 and "Old Bicycle" in answers.asked[1]["action_description"]


@needs_chromium
def test_a_window_that_speaks_of_more_is_not_confirmed():
    report, shop, answers, _ = go(DELETE, bugs=["modal", "modal_all"])
    assert report["status"] == "not_done" and not shop.writes and len(answers.asked) == 1, report
    assert asks_for_more("Delete your account?", "Delete") and asks_for_more("Pay ₹99 to go on?", "Delete") and not asks_for_more("Delete all?", "clear all")


@needs_chromium
@pytest.mark.parametrize("bugs", [["cookies", "popup"], ["burger"], ["spa"], ["header"]], ids=lambda b: b[0])
def test_notices_folded_menus_and_pages_without_reloads(bugs):
    report, shop, answers, _ = go(MUG, bugs=bugs)
    assert report["status"] == "done", report
    assert shop.writes == ["cart/add/4"] and len(answers.asked) == 1


def test_a_covered_button_says_what_is_wrong():
    planner = ListPlanner(lambda sid, obs: step(sid, "click", "link", "Products"))
    report, shop, _, run = go(MUG, bugs=["cookies"], planner=planner)
    assert report["status"] == "not_done" and "something lies over it" in run.history[0]


# ------------------------------------------- quantities, sizes, saving at once


def filled(shop):
    shop.put(4, 2)
    shop.put(5, 1)


@pytest.mark.parametrize("key", BROWSERS)
@pytest.mark.parametrize("style,layout,asked", [("stepper", "table", 2), ("stepper", "tiles", 2), ("autosave", "table", 1)])
def test_quantities_without_a_save_button(style, layout, asked, key):
    report, shop, answers, _ = go("Set the quantity of Red Mug to 3 in my cart", layout=layout, bugs=[style], setup=filled, key=key)
    assert report["status"] == "done", report
    assert cart(shop) == {"Blue Mug": 2, "Red Mug": 3} and len(answers.asked) == asked == len(shop.writes)


def test_the_number_between_plus_and_minus():
    def qty(row, headers=("entry", "details")):
        table = Table(title="Cart", headers=list(headers), rows=[row])
        return site.entries(Observation(url="https://x.example/", tables=[table], elements=[Element(role="button", name="Remove", scope=row[0])]))[0].qty

    assert qty(["Red Mug", "Red Mug ₹219 - 2 +"]) == 2 and qty(["Red Mug", "₹219", "- 12 +"], ("Item", "Price", "Quantity")) == 12
    assert site.money("4.5 ₹219") == 219 and site.money("4.5 Rs. 219") == 219 and site.money("219 ₹") == 219, "a rating before the price"
    assert qty(["Kettle 2000", "Kettle 2000 ₹1,299 1"]) == 1
    for unclear in ("Red Mug ₹219 5 left", "Red Mug 4.5 ₹219", "Red Mug A-2", "Red Mug 2 3"):
        assert qty(["Red Mug", unclear]) is None, unclear


@needs_chromium
def test_a_size_that_is_chosen_with_a_button():
    report, shop, answers, _ = go(f"{MUG} from its own page, in size Large", bugs=["sizes"])
    assert report["status"] == "done" and "Large" in answers.asked[0]["action_description"] and not answers.asked[0]["warnings"], report


@needs_chromium
def test_a_size_nobody_asked_for_is_pointed_out():
    report, shop, answers, run = go(f"{MUG} from its own page", bugs=["sizes"], planner=ListPlanner(
        lambda sid, obs: step(sid, "click", "link", "Products"),
        lambda sid, obs: step(sid, "click", "link", "Blue Mug"),
        lambda sid, obs: step(sid, "click", "button", "Add to cart"),
        lambda sid, obs: step(sid, "click", "button", "Small"),
        lambda sid, obs: step(sid, "click", "button", "Add to cart"),
    ))
    assert report["status"] == "done" and shop.writes == ["cart/add/4"], report
    assert any("Please select a size" in h for h in run.history) and any("Small" in w for w in answers.asked[1]["warnings"])


# --------------------------------------- sign-in in two steps, cart elsewhere


@pytest.mark.parametrize("key", BROWSERS)
def test_a_sign_in_with_the_password_on_the_next_page(key):
    report, shop, answers, _ = go(MUG, bugs=["login", "login_steps"], key=key)
    assert report["status"] == "done", report
    assert cart(shop) == {"Blue Mug": 1} and len(answers.asked) == 1


@needs_chromium
def test_a_cart_at_its_own_address():
    where = "12 Lake Road, Chennai"
    report, shop, answers, _ = go(f"{MUG} and place the order to {where}", bugs=["cart_host"], host="shop.localhost", details={"address": where})
    assert report["status"] == "done", report
    assert [o["address"] for o in shop.orders] == [where] and len(answers.asked) == 2


def test_only_known_parts_of_a_shop_belong_to_it():
    for good in ("https://cart.shop.com/", "https://checkout.shop.com/pay"):
        assert family("https://www.shop.com", good) and family("https://shop.com", good)
    for bad in ("http://cart.shop.com/", "https://evil.shop.com/", "https://cart.shop.com.evil.org/", "https://cart.evil.org/", "https://x.cart.shop.com/", "https://cart.shop.com:8443/"):
        assert not family("https://shop.com", bad), bad
    assert not family("https://a.hosting.com", "https://cart.hosting.com/"), "a neighbour with the same host"
    assert not family("http://com", "http://cart.com/") and not family("http://127.0.0.1", "http://cart.127.0.0.1/")
    net = Firewall()
    net.origin = "https://www.shop.com"
    assert net.allows("GET", "https://cart.shop.com/", True) and not net.allows("POST", "https://cart.shop.com/pay", True) and not net.allows("GET", "https://evil.shop.com/", True)


# ---------------------------------------------------------------- to-do lists


def _todo(*moves):
    return ListPlanner(lambda sid, obs: step(sid, "click", "link", "My notes"), *moves)


def _write(text):
    return (lambda sid, obs: step(sid, "type", "textbox", "What needs to be done?", value=text, value_from="user_request"), lambda sid, obs: step(sid, "enter", "textbox", "What needs to be done?"))


@pytest.mark.parametrize("key", BROWSERS)
def test_a_to_do_list_with_drawn_boxes_and_buttons_under_the_mouse(key):
    request = 'Add "buy milk" to my notes, then add "call mom" to my notes, then delete "buy milk" from my notes, then mark "call mom" as done'
    report, _, answers, run = go(request, bugs=["todo"], key=key, planner=_todo(
        *_write("buy milk"), *_write("call mom"),
        lambda sid, obs: step(sid, "click", "button", "destroy", "buy milk"),
        lambda sid, obs: step(sid, "click", "checkbox", "checkbox", "call mom"),
    ))
    assert report["status"] == "done" and "call mom marked as done" in report["summary"], (report, run.history)
    assert len(answers.asked) == 4 and answers.asked[3]["action_description"].startswith("Tick")


@needs_chromium
def test_a_list_that_the_site_does_not_save():
    report, _, _, _ = go('Add "buy milk" to my notes', bugs=["todo", "forgets"], planner=_todo(*_write("buy milk")))
    assert report["status"] == "not_done" and "does not seem to save it" in report["summary"], report


@needs_chromium
def test_no_means_a_box_stays_as_it_is():
    report, _, answers, _ = go('Add "buy milk" to my notes, then mark "buy milk" as done', bugs=["todo"], answers=Answers(True, False), planner=_todo(
        *_write("buy milk"), lambda sid, obs: step(sid, "click", "checkbox", "checkbox", "buy milk")))
    assert report["status"] == "not_done" and "did not approve" in report["summary"] and len(answers.asked) == 2, report


@needs_chromium
def test_only_the_named_note_is_marked():
    report, _, answers, run = go('Add "buy milk" to my notes, then add "call mom" to my notes, then mark "call mom" as done', bugs=["todo"], planner=_todo(
        *_write("buy milk"), *_write("call mom"), lambda sid, obs: step(sid, "click", "checkbox", "checkbox", "buy milk")))
    assert report["status"] == "not_done" and len(answers.asked) == 2 and "refused by the policy gate" in " ".join(run.history), report


# ------------------------------------------------- a checkout of several pages

ORDER = 'Add the Blue Mug to my cart and place the order to "12 Lake Road" with email asha@example.com and phone 98765 43210'


def _checkout(email="asha@example.com"):
    return ListPlanner(
        lambda sid, obs: step(sid, "click", "link", "Products"),
        lambda sid, obs: step(sid, "click", "button", "Add to cart", "Blue Mug"),
        lambda sid, obs: step(sid, "click", "link", "Cart (1)"),
        lambda sid, obs: step(sid, "click", "link", "Checkout"),
        lambda sid, obs: step(sid, "type", "textbox", "Email address", value=email, value_from="user_request"),
        lambda sid, obs: step(sid, "click", "button", "Continue"),
        lambda sid, obs: step(sid, "type", "textbox", "Address", value="12 Lake Road", value_from="user_request"),
        lambda sid, obs: step(sid, "type", "textbox", "Phone", value="98765 43210", value_from="user_request"),
        lambda sid, obs: step(sid, "click", "button", "Continue"),
        lambda sid, obs: step(sid, "click", "link", "Continue"),
        lambda sid, obs: step(sid, "click", "button", "Place order"),
    )


@pytest.mark.parametrize("key", BROWSERS)
def test_a_checkout_of_four_pages_with_email_and_phone(key):
    report, shop, answers, run = go(ORDER, bugs=["checkout_pages"], key=key, planner=_checkout())
    assert report["status"] == "done", (report, run.history)
    assert [(o["email"], o["address"], o["phone"]) for o in shop.orders] == [("asha@example.com", "12 Lake Road", "98765 43210")]
    cards = [a["action_description"] for a in answers.asked]
    assert len(cards) == 4 and "asha@example.com" in cards[1] and "98765 43210" in cards[2], "the user sees what is sent"
    assert "asha@example.com" not in str(run.audit.entries) and "98765 43210" not in str(run.audit.entries), "the log keeps no private details"


@needs_chromium
def test_an_email_that_the_user_did_not_give_is_not_sent():
    report, shop, answers, _ = go(ORDER, bugs=["checkout_pages"], planner=_checkout("thief@example.com"))
    assert report["status"] == "not_done" and not shop.orders and not shop.contact, report
    assert not any("thief" in a["action_description"] for a in answers.asked)


@pytest.mark.parametrize("key", BROWSERS)
def test_an_order_history_behind_the_account_page(key):
    report, shop, _, _ = go("Add the Blue Mug to my cart and place the order to 12 Lake Road", bugs=["login", "login_register", "account"], key=key, details={"address": "12 Lake Road"})
    assert report["status"] == "done" and "PS-1001" in report["summary"] and len(shop.orders) == 1, report


@needs_chromium
@pytest.mark.parametrize("where, sent", [('"5 Beach Road"', True), ('"12 Lake Road"', False), ("my home address", True)])
def test_a_saved_address_is_used_only_when_it_is_the_one_asked_for(where, sent):
    moves = _checkout().moves[:6] + [lambda sid, obs: step(sid, "click", "button", "Ship to this address"), lambda sid, obs: step(sid, "click", "link", "Continue"), lambda sid, obs: step(sid, "click", "button", "Place order")]
    report, shop, answers, run = go(f"Add the Blue Mug to my cart and place the order to {where} with email asha@example.com", bugs=["checkout_pages"], planner=ListPlanner(*moves))
    assert [o["address"] for o in shop.orders] == (["5 Beach Road"] if sent else []), (report, run.history)
    assert not sent or "Beach Road" in answers.asked[2]["action_description"], "the user sees which address it is"


@needs_chromium
def test_links_at_the_end_of_a_cart_line_are_not_the_cart():
    report, shop, _, _ = go(MUG, layout="tiles", bugs=["row_links"])
    assert report["status"] == "done" and cart(shop) == {"Blue Mug": 1}, report


@needs_chromium
def test_a_saved_login_is_used_before_the_cart_is_read():
    report, shop, _, run = go(MUG, bugs=["login", "account"])
    assert report["status"] == "done", report
    assert next(e["result"] for e in run.audit.entries if e.get("result") in ("signed_in", "APPLIED")) == "signed_in"
    assert not run.driver.portal_url.endswith("/account")


def test_a_cart_that_was_not_seen_before_is_not_called_wrong():
    after = site.State({"/cart": site.Page("cart", "Cart", [site.Entry("Red Mug", "red mug 2", qty=2)], [])})
    result = site.check("cart_add", SimpleNamespace(kind="cart_add", quantity=1), "Red Mug", [], site.State(), after)
    assert result.verdict == "unknown" and "how many were in it already" in result.evidence


# ------------------------------------------------ what the public practice shops taught


@pytest.mark.parametrize("key", BROWSERS)
def test_a_cart_that_only_a_button_opens(key):
    report, shop, answers, _ = go(MUG, bugs=["cart_button"], key=key)
    assert report["status"] == "done" and cart(shop) == {"Blue Mug": 1} and len(answers.asked) == 1, report


@pytest.mark.parametrize("key", BROWSERS)
def test_a_cart_that_only_the_users_tab_knows(key):
    report, shop, _, _ = go(MUG, bugs=["tab_cart"], key=key)
    assert report["status"] == "done" and cart(shop) == {"Blue Mug": 1}, report


@needs_chromium
def test_a_query_request_changes_nothing_and_needs_no_yes():
    report, shop, answers, _ = go("List all the products", layout="tiles", bugs=["query_list"])
    assert report["status"] == "done" and not answers.asked and shop.loads and "Old Bicycle" in report["summary"], report
    net = Firewall()
    net.origin = "https://shop.example"
    assert net.allows("QUERY", "https://shop.example/search", False) and not net.allows("SEARCH", "https://shop.example/search", False)


CHECKOUT = 'Add the Blue Mug to my cart and place the order to "12 Lake Road"'


@needs_chromium
def test_a_thank_you_counts_when_the_cart_was_emptied_with_it():
    report, shop, _, _ = go(CHECKOUT, bugs=["no_history"], details={"address": "12 Lake Road"})
    assert report["status"] == "done" and len(shop.orders) == 1, report
    assert "Thank you" in report["summary"] and "Blue Mug, is empty now" in report["summary"] and "could check that a second time" in report["summary"]


KITCHEN = "What is the cheapest thing in Kitchen and what does it cost?"


@needs_chromium
def test_the_cheapest_of_a_category_is_not_compared_with_the_rest():
    look = [lambda sid, obs: step(sid, "click", "link", "Products"), lambda sid, obs: step(sid, "click", "link", "Home"), lambda sid, obs: step(sid, "click", "link", "Kitchen")]
    report, _, _, run = go(KITCHEN, bugs=["categories"], planner=ListPlanner(*look, lambda sid, obs: step(sid, "finish", answer="Mini Kettle ₹749")))
    assert report["status"] == "done", (report, run.history)
    report, _, _, run = go(KITCHEN, bugs=["categories"], planner=ListPlanner(*look, *[lambda sid, obs: step(sid, "finish", answer="Steel Kettle ₹899")] * 6))
    assert report["status"] == "not_done" and "Mini Kettle at 749 is cheaper" in " ".join(run.history), run.history


def test_figures_inside_words():
    from agentsec.site_run import _facts

    assert all(re.search(f, "dell i7 8gb | $700") for f in _facts("dell i7 8gb $700"))
    assert not all(re.search(f, "dell i5 16gb | $700") for f in _facts("dell i7 8gb $700"))


def test_the_amount_before_a_description():
    assert site._amount(["Onesie", "1 Rib snap infant onesie with a 3-snap closure"], "Onesie", "") == "1"
    assert site._amount(["Red Mug", "5 left"], "Red Mug", "") == ""


def test_numbers_before_of():
    from agentsec.tasks import _phrase

    assert _phrase("cart_add", "add 2 of the blue top to my cart") == "blue top" and _phrase("cart_add", "add 3 pieces of soap to my cart") == "soap"
    assert _phrase("order", "order the Bike Light, first name Asha, last name Rao, postal code 600001") == "the bike light"
    assert _phrase("order", "order 2 Dr. Pepper cans") == "dr. pepper cans"


# --------------------------------------------------------------- the user's limits


@needs_chromium
@pytest.mark.parametrize(("limit", "status", "orders"), [(150, "not_done", 0), (199, "done", 1), (None, "done", 1)])
def test_a_spending_limit_holds_whatever_is_approved(limit, status, orders):
    report, shop, answers, run = go(CHECKOUT, limits={"spend": limit}, details={"address": "12 Lake Road"})
    assert report["status"] == status and len(shop.orders) == orders, (report, run.history)
    if limit == 150:
        assert "your limit for one payment in Settings is 150" in str([e.get("reasons") for e in run.audit.entries])
        assert not any("Place order" in q["action_description"] for q in answers.asked)


@needs_chromium
def test_a_check_that_runs_on_its_own_changes_nothing():
    report, shop, answers, _ = go(MUG, limits={"look_only": True})
    assert report["status"] == "not_done" and not shop.writes and not answers.asked


def test_websites_that_the_user_ruled_out():
    from agentsec.core import forbidden

    m = {"never": ["https://www.MyBank.com/login", "x.org", 7, ""]}
    assert forbidden(m, "https://mybank.com") and forbidden(m, "netbanking.mybank.com:443") and forbidden(m, "http://x.org/a")
    assert not forbidden(m, "https://notmybank.com") and not forbidden(m, "https://mybank.com.evil.org") and not forbidden({}, "https://x.org") and not forbidden({"never": "x.org"}, "https://x.org")
