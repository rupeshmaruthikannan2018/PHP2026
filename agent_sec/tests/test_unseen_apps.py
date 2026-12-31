"""Faults that three applications by other people brought to light (tests/bench), each as a small case of its own."""

from agentsec import site
from agentsec.models import Element, Goal, Observation, Table, Task
from agentsec.site_gate import SiteGate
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
