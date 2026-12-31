"""Faults that three applications by other people brought to light (tests/bench), each as a small case of its own."""

from agentsec import site
from agentsec.models import Element, Goal, Observation, Table, Task
from agentsec.gate import _closest_options
from agentsec.site_gate import SiteGate, opens_page
from agentsec.tasks import ALLOWED, plan

ORDERS = "https://shop.example/orders/"


def look(*elements, tables=(), texts=(), title="", url="https://desk.example/tickets/4/"):
    return Observation(url=url, title=title, elements=list(elements), tables=list(tables), text_blocks=list(texts))


def state(obs, kind="list"):
    return site.State({obs.url: site.Page(kind, obs.title, site.entries(obs), list(obs.text_blocks))})


def test_a_filter_above_the_list_is_no_order():
    fields = [Element(role="textbox", name=n, value="") for n in ("From", "Order number")]
    filters = Table(title="Filter", headers=["entry", "details"], rows=[["From", "From"], ["Order number", "Order number"]])
    empty = look(url=ORDERS, texts=["No orders"])
    full = look(*fields, url=ORDERS, tables=[Table(title="All orders", headers=["Order number", "Num items", "Total"], rows=[["100001", "1", "₹299.00"]]), filters])
    found = site.check("order", Task(kind="order", text="order a door mat"), "", [], state(empty, "orders"), state(full, "orders"))
    assert found.verdict == "done", found


def test_a_clock_that_goes_on_is_no_change():
    def page(age):
        return look(url="https://desk.example/dashboard/", tables=[Table(title="Unassigned", headers=["Ticket", "Queue", "Created", ""], rows=[["4. Broken chair", "Building", age, "Take Delete"]])])

    task = Task(kind="submit", text="Assign the ticket Broken chair to me")
    found = site.check("submit", task, "4. Broken chair", [], state(page("26 minutes ago")), state(page("27 minutes ago")))
    assert found.verdict != "done", found
    gone = look(url="https://desk.example/dashboard/", tables=[Table(title="Unassigned", headers=["Ticket", "Queue", "Created", ""], rows=[])])
    assert site.check("submit", task, "4. Broken chair", [], state(page("26 minutes ago")), state(gone)).verdict == "done"


def test_a_choice_with_a_number_is_the_same_as_its_number():
    entry = site.Entry("Air conditioning", "", cells={"priority": "2"})
    assert not site._mismatch(entry, [("Priority", "2. High")])
    assert site._mismatch(entry, [("Priority", "3. Normal")])
    assert site._mismatch(site.Entry("Pot", "", cells={"stock": "2"}), [("Stock", "20")])


def test_a_box_on_the_own_page_of_an_entry_belongs_to_the_entry():
    goal = Goal(kind="site", objective="", tasks=[Task(kind="submit", text='Assign the ticket "Broken chair in room 14" to me')])
    gate = SiteGate("run", goal.tasks[0].text, goal, None, True)
    gate.known = {k: site.Entry(k, k) for k in ("4. Broken chair in room 14", "3. Laptop screen flickers")}
    box = Element(role="button", name="Save ticket assignment", item="Assigned to", scope="Assigned to", submits="post")
    page = look(box, tables=[Table(headers=["entry", "details"], rows=[["Assigned to", "Assigned to"]])], texts=["Broken chair in room 14 #4", "One leg is loose."])
    assert gate.item(box, page) == "4. Broken chair in room 14"
    # a card with a price is a thing of its own, whatever the page is about
    card = Element(role="button", name="Add", item="Gold watch", scope="Gold watch ₹90,000")
    page = look(card, tables=[Table(headers=["entry", "details"], rows=[["Gold watch", "Gold watch ₹90,000"]])], texts=["Broken chair in room 14 #4"])
    assert gate.item(card, page) == "Gold watch"


def test_words_of_a_help_desk_are_changes():
    for text in ('Assign the ticket "Broken chair" to ravi', 'Close the ticket "Wrong account"', 'Put the ticket "Payslip" on hold', 'Reopen the ticket "Payslip"'):
        assert [t.kind for t in plan(text).tasks] == ["submit"], text
    assert [t.kind for t in plan('Open a new ticket in IT Support: "Mouse does not work"').tasks] == ["create"]
    assert [t.kind for t in plan("Open the ticket about the mouse").tasks] == ["read"]
    assert "delete" not in ALLOWED["submit"] and "order" not in ALLOWED["submit"]
    assert [t.kind for t in plan("Put a blue mug in my cart").tasks] == ["cart_add"]


def gate_for(text, kind, *known):
    goal = Goal(kind="site", objective=text, tasks=[Task(kind=kind, text=text, phrase=text)])
    gate = SiteGate("run", text, goal, None, True)
    gate.known = {k: site.Entry(k, k) for k in known}
    return gate, goal.tasks[0]


def test_the_way_to_a_form_is_no_change_but_a_link_that_books_is():
    def way(name, path):
        return opens_page(Element(role="link", name=name, href="https://clinic.example" + path), True)

    assert way("Book Eye test", "/appointment/request/2/") and way("Apply for leave", "/leave/form")
    assert not way("Book Eye test", "/book/2/") and not way("Book Eye test", "/slot?reserve=2") and not way("Like", "/photo/2/")


def test_the_title_of_a_form_is_no_item():
    gate, task = gate_for("Book a dental check on 12 January 2027 at 11:30", "submit", "Dental check", "Eye test", "Tue, January 12, 2027 11:30 a.m.")
    button = Element(role="button", name="Next", item="Your appointment", scope="Your appointment", submits="post")
    page = look(button, title="Dental check - Lakeside Clinic")
    gate._obs = page
    assert gate.item(button, page) == "Dental check"
    assert not gate._closest(task, "Dental check") and not gate._right_item(task, "Dental check", [])
    assert gate._closest(task, "Eye test"), "another service is still the wrong one"
    # a single card that names something else keeps its name
    other = Element(role="button", name="Renew", item="Emma", scope="Emma")
    gate.known["Emma"] = site.Entry("Emma", "emma by jane austen")
    assert gate.item(other, look(other, title="Dental check")) == "Emma"


def test_a_menu_entry_is_no_item():
    gate, _ = gate_for('Put the ticket "Payslip missing" on hold', "submit", "6. Payslip missing", "5. Cold room")
    hold = Element(role="button", name="Hold", item="Hold", scope="Payslip missing #6 Actions Edit Delete", submits="post")
    assert gate.item(hold, look(hold)) == "6. Payslip missing"
    menu = look(hold, tables=[Table(headers=["entry", "details"], rows=[["Hold", "Hold"], ["Milk", "Milk"]])])
    assert [e.name for e in site.entries(menu)] == ["Milk"]


def test_a_button_above_the_list_acts_on_the_ticked_row():
    gate, _ = gate_for('Delete the ticket "Broken chair"', "delete", "4. Broken chair", "5. Cold room")
    tick = lambda n, v: Element(role="checkbox", name="ticket id", scope=f"{n} | Open", value=v)  # noqa: E731
    go = Element(role="button", name="Go", item="Select", scope="Select", submits="post")
    assert gate.item(go, look(tick("4. Broken chair", "checked"), tick("5. Cold room", "not checked"), go)) == "4. Broken chair"
    assert gate.item(go, look(tick("4. Broken chair", "checked"), tick("5. Cold room", "checked"), go)) == "Select", "two rows are not what was asked"


def test_the_hint_of_the_model_asks_only_where_something_can_change():
    gate, _ = gate_for('Renew the loan of "Emma"', "submit", "Emma", "Persuasion")
    gate._obs = look()
    link = lambda name: Element(role="link", name=name, href="https://library.example/loans/3")  # noqa: E731
    assert gate._sends_nothing(link("Emma")) and gate._sends_nothing(Element(role="button", name="Actions"))
    assert not gate._sends_nothing(link("Renew")) and not gate._sends_nothing(Element(role="button", name="Save", submits="post"))
    assert gate.may_save(Element(role="button", name="+")) and gate.may_save(Element(role="button", name="Save"))
    assert not gate.may_save(Element(role="button", name="12")) and not gate.may_save(Element(role="button", name="Actions"))


def test_a_phone_number_without_its_country():
    gate, _ = gate_for("Book it. My phone number is +91 98765 43210", "submit")
    assert gate._in_request("9876543210") and gate._in_request("09876543210") is False
    assert not gate._in_request("9876543211") and not gate._in_request("876543210"), "a part of the number is not the number"


def test_a_long_list_of_choices_names_the_near_ones():
    countries = [f"Land {i} +{i}" for i in range(200)] + ["India +91"]
    assert "India +91" in _closest_options("India (+91)", countries) and not _closest_options("Peru", countries)


def test_an_empty_choice_is_no_other_detail():
    assert not site._mismatch(site.Entry("Cold room", "", cells={"kb item": "5"}), [("KB item", "---------")])
