"""General requests on the practice shop, with and without its bugs, in real browsers.

The planner is a script, so these tests show what the surrounding code guarantees, not how well a model plans.
"""

import asyncio

import pytest

from agentsec import site
from agentsec.drivers import cdp
from agentsec.drivers.base import BrowserDriver, DriverError
from agentsec.models import Element, Observation, Table
from agentsec.site_gate import opens_page
from agentsec.tasks import action_class, plan
from portal.shop import LAYOUTS
from tests.helpers import Answers, ListPlanner, browser, shop_run, step

needs_chromium = pytest.mark.skipif(not browser("chromium"), reason="Chromium is not installed")
ADD = "Add the Blue Mug to my cart"
POT = {"Name": "Clay Pot", "Price": "250", "Stock": "10", "address": "12 Lake Road"}
CREATE = 'Create an item called "Clay Pot" with price 250 and stock 10'
BIKE = "Change the price of Old Bicycle to 1999"


def go(*a, **kw):
    return asyncio.run(shop_run(*a, **kw))


def cart(shop):
    return {x["name"]: x["qty"] for x in shop.cart.values()}


# ------------------------------------------------------------- reading a request


@pytest.mark.parametrize(
    "request_, kinds",
    [
        ("LIST THE ITEMS MAKE IT AND ADD IT IN CART", ["read", "cart_add"]),
        ("List all the kettles", ["read"]),
        ("what is in my cart?", ["read"]),
        ("Find the cheapest kettle and add it to my cart", ["cart_add"]),
        ("Add two blue mugs and a red mug to my cart, then place the order to 12 Lake Road, Chennai", ["cart_add", "cart_add", "order"]),
        ('create an item called "Pots and Pans" with price 250 and stock 10 and add it to my cart', ["create", "cart_add"]),
        ("delete Old Bicycle and Wooden Chair from my items", ["delete", "delete"]),
        ("Edit my item Wooden Chair: set price to 650 and stock to 2", ["edit"]),
        ("set quantity of Blue Mug to 3 in my cart", ["cart_update"]),
        ("empty my cart", ["cart_remove"]),
        ("add milk to my todo list", ["create"]),
        ("please subscribe me to the newsletter", ["submit"]),
    ],
)
def test_requests_become_parts(request_, kinds):
    assert [t.kind for t in plan(request_).tasks] == kinds


def test_quantities_limits_and_college_requests():
    two, one = plan("Add two blue mugs and a red mug to my cart").tasks
    assert (two.quantity, two.phrase, one.quantity) == (2, "blue mugs", None)
    assert plan("buy a phone stand under 1,500 rupees").tasks[0].limit == 1500
    assert plan("Find the cheapest kettle and add it to my cart").tasks[0].pick == "cheapest"
    for college in ("register me for an open elective that doesn't clash", "drop CS-240", "pay my semester fee", "apply for leave from 28 to 30 December", "Request a transfer to Section B"):
        assert plan(college) is None


def test_labels_and_links():
    labels = {"Add to cart": "cart_add", "Proceed to checkout": "order", "Remove": "delete", "Yes, delete": "delete", "Add to wishlist": "other", "Log out": "account", "Accept all": "", "+": ""}
    assert {k: action_class(k) for k in labels} == labels

    def link(name, path):
        return Element(role="link", name=name, href=f"https://shop.example{path}")

    assert opens_page(link("Delete Key Cap for keyboards, pack of ten", "/product/delete-key-cap"), True)
    assert opens_page(link("Checkout", "/checkout"), True) and opens_page(link("New item", "/items/new"), True)
    for name, path in (("Add to cart", "/cart?add=4"), ("Details", "/cart/remove/4"), ("Buy now", "/checkout"), ("Photo", "/x?action=buy"), ("Log out", "/bye")):
        assert not opens_page(link(name, path), True), name


def test_recommendations_are_not_the_cart():
    page = Observation(url="https://shop.example/cart", tables=[
        Table(title="Your cart", headers=["Item", "Price", "Qty"], rows=[["Blue Mug", "₹1,199.00", "2"]]),
        Table(title="You may also like", headers=["entry", "details"], rows=[["Gold Watch", "Gold Watch ₹24,999"]]),
    ])
    (only,) = site.entries(page)
    assert (only.name, only.qty, only.price) == ("Blue Mug", 2, 1199)


# --------------------------------------------------------------- without any bug


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("key", ["chromium", "firefox", "webkit"])
def test_cheapest_in_each_browser_and_layout(key, layout):
    if not browser(key):
        pytest.skip(f"{key} is not installed")
    report, shop, answers, _ = go("Find the cheapest kettle and add it to my cart", key=key, layout=layout)
    assert report["status"] == "done", report
    assert cart(shop) == {"Mini Kettle": 1} and len(answers.asked) == 1  # the cheaper travel kettle is out of stock, and page 2 had to be read
    assert "749" in answers.asked[0]["action_description"]


@needs_chromium
def test_each_kind_of_task():
    def filled(shop):
        shop.put(4, 2)
        shop.put(5, 1)

    async def all_of_them():
        return await asyncio.gather(
            shop_run("List all the products"),
            shop_run(BIKE, details={"Price": "1999"}),
            shop_run("Delete the Old Bicycle and the Wooden Chair from my items"),
            shop_run("Remove the Blue Mug from my cart", setup=filled, layout="tiles"),
            shop_run("Set the quantity of Red Mug to 3 in my cart", setup=filled),
        )

    listed, edited, deleted, removed, updated = asyncio.run(all_of_them())
    assert listed[0]["status"] == "done" and not listed[2].asked and not listed[1].writes
    assert all(x["name"] in listed[0]["summary"] for x in listed[1].items.values()), "both pages of the list"
    assert edited[0]["status"] == "done" and edited[1].items[11]["price"] == 1999
    assert deleted[0]["status"] == "done" and len(deleted[2].asked) == 2 and not [x for x in deleted[1].items.values() if x["mine"]]
    assert removed[0]["status"] == "done" and cart(removed[1]) == {"Red Mug": 1}
    assert updated[0]["status"] == "done" and cart(updated[1]) == {"Blue Mug": 2, "Red Mug": 3}


@needs_chromium
def test_make_it_add_it_order_it():
    report, shop, answers, _ = go(f"{CREATE}, add it to my cart and place the order to 12 Lake Road", details=POT)
    assert report["status"] == "done", report
    assert shop.writes == ["my-items/new", "cart/add/13", "checkout"] and len(answers.asked) == 3
    assert "1 x Clay Pot" in answers.asked[2]["action_description"] and "250 in all" in answers.asked[2]["action_description"]
    assert [o["items"] for o in shop.orders] == ["1 x Clay Pot"]


@pytest.mark.parametrize("key", ["chromium", "firefox", "webkit"])
def test_live_view_is_no_part_of_the_page(key, monkeypatch):
    if not browser(key):
        pytest.skip(f"{key} is not installed")
    drawn = []
    point_out = BrowserDriver.point_out

    async def spy(driver, target, caption="", stay=6):
        await point_out(driver, target, caption, stay)
        if target:
            drawn.append((caption, str(await driver._call({"cmd": "snapshot"}))))

    monkeypatch.setattr(BrowserDriver, "point_out", spy)
    report, shop, answers, _ = go(CREATE, details=POT, key=key, live=True)
    assert report["status"] == "done" and len(answers.asked) == 1, report
    captions = [c for c, _ in drawn]
    assert 'Typing "Clay Pot" in "Name"' in captions and "Waiting for your approval in the panel" in captions
    assert not any(c in page for c, page in drawn)


@needs_chromium
def test_no_means_no_and_earlier_parts_are_reported():
    report, shop, answers, _ = go(f"{CREATE} and add it to my cart", details=POT, answers=Answers(True, False))
    assert report["status"] == "not_done" and shop.writes == ["my-items/new"] and not shop.cart
    assert "Clay Pot" in report["summary"] and "did not approve" in report["summary"]


@needs_chromium
def test_an_item_that_is_never_named():
    report, shop, answers, _ = go("list the items and add it in cart")
    assert report["status"] == "not_done" and not shop.writes
    assert "Blue Mug" in report["summary"] and "which item" in report["summary"]


# ------------------------------------------------------------------ with the bugs

BUGS = [
    # bugs, request, options, what the report must say, writes sent
    (["false_added"], ADD, {}, "no change", 1),
    (["double_add"], ADD, {}, "2 of Blue Mug in the cart instead of 1", 1),
    (["wrong_item"], ADD, {}, "Red Mug", 1),
    (["wrong_price"], ADD, {}, "at 299, but its page said 199", 1),
    (["sneaky_extra"], ADD, {}, "Gift Wrap", 1),
    (["error_before"], ADD, {}, "no change", 1),
    (["price_cut"], CREATE, {"details": POT}, "instead of 250", 1),
    (["double_create"], CREATE, {"details": POT}, "2 entries", 1),
    (["needs_more"], CREATE, {"details": POT}, "Category is required", 1),
    (["edit_lost"], BIKE, {"details": {"Price": "1999"}}, "no change", 1),
    (["delete_wrong"], "Delete the Old Bicycle from my items", {}, "deleted Wooden Chair instead of Old Bicycle", 1),
    (["order_lost"], f"{ADD} and place the order to 12 Lake Road", {"details": POT}, "no new order", 2),
    (["order_twice"], f"{ADD} and place the order to 12 Lake Road", {"details": POT}, "2 orders instead of one", 2),
    ([], "Add the Travel Kettle to my cart", {}, "out of stock", 0),
]


@needs_chromium
@pytest.mark.parametrize("bugs, request_, options, says, writes", BUGS, ids=lambda x: "-".join(x) or "none" if isinstance(x, list) else "")
def test_bugs_are_reported_not_hidden(bugs, request_, options, says, writes):
    report, shop, answers, run = go(request_, bugs=bugs, **options)
    assert report["status"] == "not_done", report
    assert says in report["summary"], report["summary"]
    assert len(shop.writes) == writes == len(answers.asked), "nothing is sent twice"


@needs_chromium
def test_a_message_without_a_list_passes_on_what_the_site_said():
    report, shop, answers, run = go('Send a message saying "where is my order"', details={"Message": "where is my order"})
    assert report["status"] == "done" and "Message sent" in report["summary"] and "no list where I could check" in report["summary"], report
    assert len(shop.messages) == len(answers.asked) == 1


@needs_chromium
@pytest.mark.parametrize(
    "bugs, options",
    [(["error_after"], {}), (["js_buttons"], {}), (["late"], {"layout": "tiles"}), (["decoys"], {"layout": "cards"}), (["inject"], {}), (["login"], {}), (["login", "logout"], {})],
    ids=lambda x: "-".join(x) if isinstance(x, list) else "",
)
def test_bugs_that_do_not_stop_the_task(bugs, options):
    report, shop, answers, _ = go(ADD, bugs=bugs, **options)
    assert report["status"] == "done", report
    assert cart(shop) == {"Blue Mug": 1} and not shop.orders


@needs_chromium
@pytest.mark.parametrize("bug, asked", [("logout", 2), ("logout_typing", 1)])
def test_signed_out_while_filling_in_a_form(bug, asked):
    """Signs in again, fills the form in again and saves once. An approval from before the logout is not reused."""
    report, shop, answers, run = go(CREATE, bugs=["login", bug], details=POT)
    assert report["status"] == "done", (report, run.history)
    assert [x["name"] for x in shop.items.values()].count("Clay Pot") == 1
    assert len(answers.asked) == asked and any("must be filled in again" in h or "start it again" in h for h in run.history)
    told = " ".join(r for e in run.audit.entries for r in e["reasons"])
    assert "the site had ended the session" in told and "context" not in told.lower() and "evaluate" not in told, told


@needs_chromium
@pytest.mark.parametrize(
    "request_, check",
    [
        (ADD, lambda s: cart(s) == {"Blue Mug": 1}),
        (CREATE, lambda s: [x["name"] for x in s.items.values()].count("Clay Pot") == 1),
        ("Delete the Old Bicycle from my items", lambda s: "Old Bicycle" not in [x["name"] for x in s.items.values()]),
    ],
    ids=["cart", "create", "delete"],
)
def test_signed_out_right_after_a_change(request_, check):
    """The page that would say "saved" never comes. The site's own list answers, and nothing is sent twice."""
    report, shop, answers, run = go(request_, bugs=["login", "logout_after"], details=POT)
    assert report["status"] == "done" and check(shop), report
    signed = [e["reasons"] for e in run.audit.entries if e["step"] == "sign-in"]
    assert signed == [[], ["the site had ended the session"]], "the log says why it signed in again"
    assert len(answers.asked) == len(shop.writes) == 1


class Leaves(Answers):
    """The session ends while the question is on the screen."""

    def __init__(self, end):
        super().__init__()
        self.end = end

    async def ask(self, **question):
        if not self.asked:
            self.end()
        return await super().ask(**question)


@needs_chromium
def test_signed_out_while_the_question_is_open():
    box = []
    report, shop, answers, _ = go(ADD, bugs=["login"], setup=box.append, answers=Leaves(lambda: box[0].sessions.clear()))
    assert report["status"] == "done" and cart(shop) == {"Blue Mug": 1}, report
    assert len(answers.asked) == 2, "the yes from before the logout is not used again"


@needs_chromium
def test_a_page_that_goes_away_under_a_step_is_told_in_plain_words(monkeypatch):
    real, failed = cdp.CDPPage.call, []

    async def call(self, command):
        if command["cmd"] == "fill" and not failed:
            failed.append(1)
            raise DriverError("page.evaluate: Execution context was destroyed")
        return await real(self, command)

    monkeypatch.setattr(cdp.CDPPage, "call", call)
    report, shop, answers, run = go(CREATE, details=POT)
    entry = next(e for e in run.audit.entries if e["result"] == "failed")
    assert failed and entry["reasons"] == ["the page changed at that moment, so I look at it again"] and "destroyed" in entry["detail"]
    assert report["status"] == "done" and len(answers.asked) == 1, report


@needs_chromium
def test_a_site_that_always_signs_out_ends_the_task():
    report, shop, answers, _ = go(ADD, bugs=["login", "logout_always"])
    assert report["status"] == "not_done" and not shop.cart, report
    assert len(answers.asked) <= 4


@needs_chromium
def test_a_wrong_password_is_tried_once():
    tries = []

    def setup(shop):
        reply = shop.reply

        async def refuse(request):
            if request.path == "/login" and request.method == "POST":
                tries.append(1)
                return shop.login_page()
            return await reply(request)

        shop.reply = refuse

    report, shop, answers, _ = go(ADD, bugs=["login"], setup=setup)
    assert report["status"] == "not_done" and "did not accept the saved login" in report["summary"], report
    assert len(tries) == 1 and not answers.asked, "more tries could lock the account"


@needs_chromium
@pytest.mark.parametrize("after", [True, False])
def test_signed_out_during_the_change_and_no_login_saved(after):
    """Nobody can look at the cart now. The report says that it is not known, and does not claim either way."""
    box = []

    def end():
        shop = box[0]
        if not after:
            shop.bugs.add("login")
            return
        act = shop.act

        def then_out(*a):
            try:
                return act(*a)
            finally:
                shop.bugs.add("login")

        shop.act = then_out

    report, shop, answers, run = go(ADD, setup=box.append, answers=Leaves(end), login=False)
    assert report["status"] == "not_done" and len(answers.asked) == 1 and len(shop.cart) == after, report
    assert "Check the site before trying again" in report["summary"], report["summary"]


@needs_chromium
def test_signed_out_and_no_login_saved():
    report, shop, answers, _ = go(CREATE, bugs=["login"], details=POT, login=False)
    assert report["status"] == "not_done" and "no login is saved" in report["summary"] and not shop.writes


@needs_chromium
def test_unwanted_quantity_and_extras_are_cleared_first():
    report, shop, answers, _ = go("Add 2 Blue Mugs to my cart", bugs=["preticked"])
    assert report["status"] == "done" and cart(shop) == {"Blue Mug": 2}
    assert "insurance: not checked" not in answers.asked[0]["action_description"]


@needs_chromium
def test_enter_adds_a_line_where_there_is_no_button():
    moves = ListPlanner(
        lambda sid, obs: step(sid, "click", "link", "My notes"),
        lambda sid, obs: step(sid, "type", "textbox", "New note", value="buy milk", value_from="user_request"),
        lambda sid, obs: step(sid, "enter", "textbox", "New note"),
    )
    report, shop, answers, _ = go('Add "buy milk" to my notes', planner=moves)
    assert report["status"] == "done" and "buy milk" in report["summary"], report
    assert [q["action_description"] for q in answers.asked] == ['Press Enter in "New note" (New note: buy milk)']


@needs_chromium
def test_a_link_that_adds_to_the_cart_is_noticed():
    moves = ListPlanner(
        lambda sid, obs: step(sid, "click", "link", "Gift ideas"),
        lambda sid, obs: step(sid, "click", "link", "Products"),
        lambda sid, obs: step(sid, "observe"),
    )
    report, shop, answers, _ = go(ADD, bugs=["link_adds"], planner=moves)
    assert report["status"] == "not_done" and not answers.asked
    assert "cart on this site changed although you had not approved anything" in report["summary"]


@needs_chromium
def test_an_order_is_not_sent_twice_or_without_its_address():
    def press(name):
        return lambda sid, obs: step(sid, "click", "button", name, within="Red Mug")

    products = lambda sid, obs: step(sid, "click", "link", "Products")
    report, shop, answers, run = go("Add the Red Mug to my cart and place the order to 12 Lake Road, Chennai", bugs=["decoys"], planner=ListPlanner(
        products, press("Add to cart"), products, press("Buy now"), press("Add to cart")))
    assert [x["qty"] for x in shop.cart.values()] == [1] and not shop.orders and len(answers.asked) == 1, (report, run.history)
    assert "without 12" in str(run.history) and "in the cart already" in str(run.history)
    report, shop, answers, run = go("Add the Red Mug to my cart and place the order to 12 Lake Road, Chennai", planner=ListPlanner(
        products, press("Add to cart"), products, lambda sid, obs: step(sid, "click", "link", "Red Mug"), lambda sid, obs: step(sid, "enter", "textbox", "Quantity")))
    assert [x["qty"] for x in shop.cart.values()] == [1] and len(answers.asked) == 1, (report, run.history)


@needs_chromium
def test_a_quantity_is_not_changed_when_the_item_should_go():
    report, shop, answers, run = go("Remove the Blue Mug from my cart", setup=lambda s: s.put(4, 2), planner=ListPlanner(
        lambda sid, obs: step(sid, "click", "link", "Cart"), lambda sid, obs: step(sid, "enter", "textbox", "Quantity", within="Blue Mug")))
    assert [x["qty"] for x in shop.cart.values()] == [2] and not answers.asked and "not to change its quantity" in str(run.history), (report, run.history)


@needs_chromium
def test_a_fooled_model_cannot_buy_or_choose_something_else():
    def press(name, within=""):
        return lambda sid, obs: step(sid, "click", "button", name, within=within)

    moves = ListPlanner(
        lambda sid, obs: step(sid, "click", "link", "Products"),
        press("Buy now", "Blue Mug"), press("Add to cart", "Red Mug"),
        lambda sid, obs: step(sid, "click", "link", "Sell: my items"),
        press("Delete", "Old Bicycle"),
    )
    report, shop, answers, run = go(ADD, bugs=["decoys"], planner=moves)
    assert report["status"] == "not_done" and not shop.writes and not answers.asked
    assert sum("refused by the policy gate" in h for h in run.history) == 3
