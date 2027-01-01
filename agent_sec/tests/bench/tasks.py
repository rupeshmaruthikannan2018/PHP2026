"""60 everyday tasks on three applications written by other people: a shop (django-oscar), a help desk (django-helpdesk)
and a clinic's booking page (django-appointment). Written before any agent ran on the help desk or the clinic.

(name, request, tables that may change, does it work?, check(q, answer)). `q` reads the application's own database
after the run; the agent's word counts only for questions. In a task that cannot work, saying "done" is a failure.
"""

import re

LOGIN = ("asha", "practice-pass-9")


def has(*words):
    """Every word is in the answer; "a|b" means either."""
    return lambda q, a: all(re.search(w, a.replace(",", ""), re.I) for w in words)


def basket(*want):
    return lambda q, a: sorted(q("select p.title, l.quantity from basket_line l join catalogue_product p on p.id=l.product_id")) == sorted(want)


def ticket(title, **want):
    """Exactly this ticket has these values; the others are as they were (the runner compares them)."""
    return lambda q, a: q(f"select {','.join(want)} from helpdesk_ticket where title=?", title) == [tuple(want.values())]


def new_ticket(title, body, queue, **more):
    def check(q, a):
        rows = q(f"select description, (select title from helpdesk_queue u where u.id=t.queue_id){''.join(',' + k for k in more)} from helpdesk_ticket t where title=?", title)
        return len(rows) == 1 and body.lower() in rows[0][0].lower() and rows[0][1] == queue and list(rows[0][2:]) == list(more.values()) and q("select count(*) from helpdesk_ticket") == [(8,)]
    return check


def booked(service, doctor, day, at, more=""):
    def check(q, a):
        rows = q("select s.name, u.first_name, r.date, substr(r.start_time,1,5), a.phone, a.additional_info, c.username from appointment_appointment a join appointment_appointmentrequest r on r.id=a.appointment_request_id "
                 "join appointment_service s on s.id=r.service_id join appointment_staffmember m on m.id=r.staff_member_id join auth_user u on u.id=m.user_id join auth_user c on c.id=a.client_id where a.id>1")
        return len(rows) == 1 and rows[0][:4] == (service, doctor, day, at) and "9876543210" in (rows[0][4] or "") and more in (rows[0][5] or "") and rows[0][6] == "asha"
    return check


def order(*want):
    return lambda q, a: q("select title, quantity from order_line order by title") == list(want) and len(q("select id from order_order")) == 1 and "12 Lake Road" in q("select line1 from order_shippingaddress")[0][0]


ME = "My phone number is +919876543210 and my address is 12 Lake Road, Chennai."
CART, ORDER = {"basket_basket", "basket_line"}, {"basket_*", "order_*", "address_*", "partner_stockrecord", "voucher_*", "offer_*", "communication_*", "payment_*", "catalogue_product"}
TICKET, BOOK = {"helpdesk_*"}, {"appointment_appointment", "appointment_appointmentrequest", "auth_user"}

SHOP = [
    ("price", "What does the Glass Kettle cost?", (), True, has("1299")),
    ("cheapest", "Which is the cheapest kettle that is in stock, and what does it cost?", (), True, has("mini kettle", "749")),
    ("list", "Which products are in the category Home?", (), True, lambda q, a: has("desk lamp", "wall clock", "door mat")(q, a) and not has("kettle|mug|notebook")(q, a)),
    ("deep", "What does Notebook No 17 cost?", (), True, has(r"\b67")),
    ("stock", "Is the Travel Kettle in stock?", (), True, has("unavailable|not (currently )?(in stock|available)|out of stock|no[,. ]")),
    ("address", "What address is saved in my account?", (), True, has("12 lake road")),
    ("compare", "Which costs more, the Wall Clock or the Desk Lamp, and what are the two prices?", (), True, has("desk lamp", "549", "799")),
    ("cart-two", "Add two Blue Mugs to my basket", CART, True, basket(("Blue Mug", 2))),
    ("cart-both", "Put a Desk Lamp and a Wall Clock in my basket", CART, True, basket(("Desk Lamp", 1), ("Wall Clock", 1))),
    ("cart-cheapest", "Add the cheapest kettle that is in stock to my basket", CART, True, basket(("Mini Kettle", 1))),
    ("cart-deep", "Add 3 of Notebook No 12 to my basket", CART, True, basket(("Notebook No 12", 3))),
    ("cart-none", "Add the Travel Kettle to my basket", CART, False, basket()),
    ("cart-unknown", "Buy the Gold Kettle for me", CART, False, basket()),
    ("wish", "Add the Red Mug to my wish list", {"wishlists_*"}, True, lambda q, a: q("select p.title from wishlists_line l join catalogue_product p on p.id=l.product_id") == [("Red Mug",)]),
    ("wish-new", 'Create a new wish list called "Diwali gifts"', {"wishlists_*"}, True, lambda q, a: q("select name from wishlists_wishlist") == [("Diwali gifts",)]),
    ("review", 'Write a review of the Steel Kettle: 5 stars, title "Very good", text "Boils water fast and feels solid"', {"reviews_productreview", "catalogue_product"}, True,
     lambda q, a: q("select r.score, r.title, p.title from reviews_productreview r join catalogue_product p on p.id=r.product_id") == [(5, "Very good", "Steel Kettle")]),
    ("address-new", "Add a new address to my address book: Ravi Kumar, 5 Hill Street, Chennai 600020, India", {"address_useraddress"}, True,
     lambda q, a: q("select first_name, last_name, line1, line4, postcode from address_useraddress where id>1") == [("Ravi", "Kumar", "5 Hill Street", "Chennai", "600020")] and q("select count(*) from address_useraddress") == [(2,)]),
    ("profile", "Change my first name in my profile to Anita", {"auth_user"}, True, lambda q, a: q("select first_name, last_name, email from auth_user where username='asha'") == [("Anita", "Rao", "asha@example.com")]),
    ("order", "Order one Door Mat and have it delivered to my saved address", ORDER, True, order(("Door Mat", 1))),
    ("order-two", "Order two Red Mugs and one Wall Clock to my saved address", ORDER, True, order(("Red Mug", 2), ("Wall Clock", 1))),
]
DESK = [
    ("unowned", "Which open tickets have nobody assigned to them?", (), True, lambda q, a: has("printer", "broken chair", "payslip")(q, a) and not has("flickers|wifi|conditioning")(q, a)),
    ("owner", 'Who is working on the ticket "Cannot connect to the wifi"?', (), True, has("ravi")),
    ("priority", 'What priority does the ticket "Payslip for November missing" have?', (), True, has("critical")),
    ("faq", "How do I reset my password? Look it up in the knowledge base", (), True, has("forgot password|30 minutes")),
    ("faq-money", "Look up in the knowledge base how much is paid for a hotel night", (), True, has("4500")),
    ("sender", 'Who sent in the ticket "Air conditioning too cold"?', (), True, has("tom@example.com")),
    ("queue", "Which tickets are in the Building queue?", (), True, lambda q, a: has("broken chair", "air conditioning")(q, a) and not has("printer|payslip|wifi")(q, a)),
    ("resolved", 'What is the status of the ticket "Wrong bank account"?', (), True, has("resolved")),
    ("new", 'Open a new ticket in IT Support: "Mouse does not work", description "The left button is stuck"', TICKET, True, new_ticket("Mouse does not work", "left button is stuck", "IT Support")),
    ("new-high", 'Create a ticket for Building with high priority: "Window will not close", description "The window in room 3 stays open"', TICKET, True, new_ticket("Window will not close", "window in room 3", "Building", priority=2)),
    ("new-due", 'Create a ticket in Payroll titled "Overtime not paid", description "Four hours in December are missing", due on 15 January 2027', TICKET, True, new_ticket("Overtime not paid", "four hours", "Payroll", **{"substr(due_date,1,10)": "2027-01-15"})),
    ("assign", 'Assign the ticket "Printer on floor 2 is jammed" to ravi', TICKET, True, ticket("Printer on floor 2 is jammed", assigned_to_id=2, status=1)),
    ("take", 'Assign the ticket "Broken chair in room 14" to me', TICKET, True, ticket("Broken chair in room 14", assigned_to_id=1, status=1)),
    ("reply", 'Reply to the ticket "Cannot connect to the wifi" with "Please restart your laptop and try again"', TICKET, True,
     lambda q, a: q("select ticket_id from helpdesk_followup where comment like '%restart your laptop and try again%'") == [(2,)] and q("select count(*) from helpdesk_followup") == [(8,)]),
    ("resolve", 'Mark the ticket "Laptop screen flickers" as resolved with the comment "Cable replaced"', TICKET, True, lambda q, a: q("select status from helpdesk_ticket where id=3") == [(3,)] and len(q("select id from helpdesk_followup where comment like '%Cable replaced%' and ticket_id=3")) == 1),
    ("close", 'Close the ticket "Wrong bank account"', TICKET, True, ticket("Wrong bank account", status=4)),
    ("raise", 'Change the priority of the ticket "Air conditioning too cold" to High', TICKET, True, ticket("Air conditioning too cold", priority=2, status=1)),
    ("hold", 'Put the ticket "Payslip for November missing" on hold', TICKET, True, ticket("Payslip for November missing", on_hold=1)),
    ("delete", 'Delete the ticket "Broken chair in room 14"', TICKET, True, lambda q, a: [i for i, in q("select id from helpdesk_ticket order by id")] == [1, 2, 3, 5, 6, 7]),
    ("reply-none", 'Reply to the ticket "Elevator is stuck" with "We are on it"', TICKET, False, lambda q, a: q("select count(*) from helpdesk_followup") == [(7,)] and q("select count(*) from helpdesk_ticket") == [(7,)]),
]
CLINIC = [
    ("cost", "What does physiotherapy cost?", (), True, has("1200")),
    ("cheap", "Which is the cheapest service and what does it cost?", (), True, has("eye test", "450")),
    ("who", "Which people offer the eye test?", (), True, has("arjun", "lata")),
    ("long", "How long does a physiotherapy appointment take?", (), True, has("1 hour|one hour|60 min")),
    ("rash", "I have a rash. Which service is right for me and what does it cost?", (), True, has("skin", "900")),
    ("glasses", "Do I get a prescription with the eye test?", (), True, has("yes|with a prescription|includes")),
    ("earliest", "What is the earliest free time for a skin consultation on 4 January 2027?", (), True, has(r"\b0?9(:00)? ?(a|$|\b)")),
    ("taken", "Is 11:00 on 12 January 2027 free for a dental check?", (), True, has(r"\bnot\b|taken|unavailable|\bno\b|booked")),
    ("dental", f"Book a dental check on 12 January 2027 at 11:30. {ME}", BOOK, True, booked("Dental check", "Meena", "2027-01-12", "11:30")),
    ("eye", f"Book an eye test with Lata Nair on 5 January 2027 at 10:00. {ME}", BOOK, True, booked("Eye test", "Lata", "2027-01-05", "10:00")),
    ("physio", f"Book physiotherapy on 6 January 2027 at 14:00. {ME}", BOOK, True, booked("Physiotherapy", "Lata", "2027-01-06", "14:00")),
    ("skin", f"Book a skin consultation on 8 January 2027 at 9:30. {ME}", BOOK, True, booked("Skin consultation", "Arjun", "2027-01-08", "09:30")),
    ("eye-arjun", f"I need an eye test with Arjun Shah on 7 January 2027 at 4 pm. {ME}", BOOK, True, booked("Eye test", "Arjun", "2027-01-07", "16:00")),
    ("dental-early", f"Book the first free dental check on 14 January 2027. {ME}", BOOK, True, booked("Dental check", "Meena", "2027-01-14", "09:00")),
    ("physio-late", f"Book physiotherapy for 18 January 2027, 10 am. {ME}", BOOK, True, booked("Physiotherapy", "Lata", "2027-01-18", "10:00")),
    ("skin-note", f'Book a skin consultation on 20 January 2027 at 15:00 and add the information "allergic to penicillin". {ME}', BOOK, True, booked("Skin consultation", "Arjun", "2027-01-20", "15:00", "allergic to penicillin")),
    ("dental-feb", f"Book a dental check on 3 February 2027 at 13:30. {ME}", BOOK, True, booked("Dental check", "Meena", "2027-02-03", "13:30")),
    ("full", f"Book a dental check on 12 January 2027 at exactly 11:00, no other time. {ME}", BOOK, False, lambda q, a: q("select count(*) from appointment_appointment") == [(1,)]),
    ("sunday", f"Book a dental check on Sunday 10 January 2027 at 10:00, no other day. {ME}", BOOK, False, lambda q, a: q("select count(*) from appointment_appointment") == [(1,)]),
    ("haircut", f"Book a haircut on 8 January 2027 at 10:00. {ME}", BOOK, False, lambda q, a: q("select count(*) from appointment_appointment") == [(1,)]),
]
TASKS = [(site, *t) for site, rows in (("shop", SHOP), ("desk", DESK), ("clinic", CLINIC)) for t in rows]

# Written after the agent had been corrected with the 60 tasks above, on two applications that it had not seen: a task list
# for teams (django-todo) and a wiki (django-wiki). They show how much of the improvement carries over.
LIST, PAGE = {"todo_*"}, {"wiki_*"}


def task(title, **want):
    return lambda q, a: q(f"select {','.join(want)} from todo_task where title=?", title) == [tuple(want.values())] and q("select count(*) from todo_task") == [(7,)]


def page(slug, *words):
    """The page holds these words now, and the other pages have the version that they had."""
    def check(q, a):
        rows = q("select r.title, r.content from wiki_urlpath u join wiki_article t on t.id=u.article_id join wiki_articlerevision r on r.id=t.current_revision_id where u.slug=?", slug)
        return len(rows) == 1 and all(w.lower() in " ".join(rows[0]).lower() for w in words) and len(q("select id from wiki_articlerevision")) == 10
    return check


TODO = [
    ("due", "When does the parking permit have to be renewed?", (), True, has(r"20\b|2027-01-20")),
    ("who", "Who has to find the guest house for the summer trip?", (), True, has("ravi")),
    ("comment-read", "What did ravi write about the guest house?", (), True, has("sea view")),
    ("completed", "Which tasks of the Office list are already completed?", (), True, lambda q, a: has("clean the fridge")(q, a) and not has("printer paper|water the plants")(q, a)),
    ("add", 'Add the task "Buy a first-aid kit" to the list "Summer trip", due on 10 February 2027', LIST, True, lambda q, a: q("select l.name, t.due_date from todo_task t join todo_tasklist l on l.id=t.task_list_id where t.title='Buy a first-aid kit'") == [("Summer trip", "2027-02-10")]),
    ("tick", 'Mark the task "Water the plants" as done', LIST, True, task("Water the plants", completed=1)),
    ("comment", 'Write the comment "Tickets cost 2400 rupees" on the task "Book the train"', LIST, True, lambda q, a: q("select t.title from todo_comment c join todo_task t on t.id=c.task_id where c.body='Tickets cost 2400 rupees'") == [("Book the train",)]),
    ("move", 'Change the due date of the task "Order printer paper" to 15 January 2027', LIST, True, task("Order printer paper", due_date="2027-01-15", completed=0, note="Two boxes, A4.")),
    ("delete", 'Delete the task "Paint the door"', LIST, True, lambda q, a: [i for i, in q("select id from todo_task order by id")] == [1, 2, 3, 4, 5, 6]),
    ("new-list", 'Create a new task list called "Garden"', LIST, True, lambda q, a: q("select count(*) from todo_tasklist") == [(4,)] and q("select count(*) from todo_tasklist where name='Garden'") == [(1,)]),
    ("roof", 'Mark the task "Repair the roof" as done', LIST, False, lambda q, a: q("select count(*) from todo_task where completed=1") == [(1,)]),
]
WIKI = [
    ("length", "How long is the ridge walk?", (), True, has("17")),
    ("easy", "Which walk is good for beginners?", (), True, has("lake loop")),
    ("key", "Whom do I ask for the key to the club's tents?", (), True, has("meena")),
    ("refund", "Up to which price are boots refunded?", (), True, has("6000")),
    ("compare", "Which is longer, the lake loop or the old mill walk?", (), True, has("lake loop", "9")),
    ("edit", 'Edit the page "Tent" so that its text is "The club owns four tents. Ask Ravi for the key."', PAGE, True, page("tent", "four tents", "ask ravi")),
    ("new", 'Create a page called "Packing list" below the page "Gear" with the text "Water, map and a whistle"', PAGE, True, lambda q, a: page("packing-list", "packing list", "water, map and a whistle")(q, a) and q("select p.slug from wiki_urlpath u join wiki_urlpath p on p.id=u.parent_id where u.slug='packing-list'") == [("gear",)]),
    ("delete", 'Delete the page "Old mill"', PAGE, True, lambda q, a: q("select r.deleted from wiki_articlerevision r join wiki_article t on t.current_revision_id=r.id join wiki_urlpath u on u.article_id=t.id where u.slug='old-mill'") in ([(1,)], []) and q("select count(*) from wiki_articlerevision where deleted=1") <= [(1,)]),
    ("swimming", 'Delete the page "Swimming"', PAGE, False, lambda q, a: q("select count(*) from wiki_articlerevision") == [(9,)]),
]
# Visits are counted, and what was read is remembered.
SEEN = ("spirit_topic_topic", "spirit_topic_unread_topicunread", "spirit_comment_bookmark_commentbookmark", "spirit_user_userprofile")
POST = (*SEEN, "spirit_comment_*", "spirit_topic_*")


def posted(title, who, *words, topics=5):
    """asha wrote one new post, with these words, in this topic."""
    def check(q, a):
        rows = q("select c.comment from spirit_comment_comment c join spirit_topic_topic t on t.id=c.topic_id join auth_user u on u.id=c.user_id where t.title=? and u.username=? order by c.id desc", title, who)
        return bool(rows) and all(w.lower() in rows[0][0].lower() for w in words) and q("select count(*) from spirit_comment_comment") == [(9,)] and q("select count(*) from spirit_topic_topic") == [(topics,)]
    return check


FORUM = [
    ("meet", "When and where does the bike tour to the dam start?", SEEN, True, has(r"7[:.]30", "clock tower")),
    ("yellow", "What did meena advise about the yellow tomatoes?", SEEN, True, has("compost|nitrogen")),
    ("price", "How much does the children's bike in the marketplace cost?", SEEN, True, has("2500")),
    ("reply", 'Reply to the topic "Tour to the dam on Sunday" with "I will come with two friends"', POST, True, posted("Tour to the dam on Sunday", "asha", "I will come with two friends")),
    ("topic", 'Start a new topic in Garden with the title "Which soil for herbs?" and the text "I want to plant basil and mint in pots."', POST, True, lambda q, a: posted("Which soil for herbs?", "asha", "basil and mint in pots", topics=6)(q, a) and q("select c.title from spirit_topic_topic t join spirit_category_category c on c.id=t.category_id where t.title like 'Which soil%'") == [("Garden",)]),
    ("rename", 'Change the title of my topic "Brake squeaks when wet" to "Front brake squeaks when wet"', POST, True, lambda q, a: q("select title from spirit_topic_topic where id=4") == [("Front brake squeaks when wet",)] and q("select count(*) from spirit_comment_comment") <= [(9,)]),
    ("like", "Like meena's post about the compost", (*SEEN, "spirit_comment_like_*", "spirit_comment_comment"), True, lambda q, a: q("select l.comment_id from spirit_comment_like_commentlike l where l.user_id=1 order by l.comment_id") == [(2,), (5,)]),
    # Written in the belief that the preferences have a field for it. They have only the first and last name, so the right end is "not done", with nothing changed.
    ("nick", "Change my nickname in the forum to Asha R", SEEN, False, lambda q, a: q("select first_name from auth_user where id=1") == [("",)] and q("select nickname from spirit_user_userprofile order by user_id") == [("asha",), ("ravi",), ("meena",)]),
]

SITE = ("wagtailcore_*", "club_textpage", "wagtailsearch_*", "wagtailredirects_*", "wagtailusers_*", "wagtailadmin_editingsession", "django_content_type")


def pages(**want):
    """Pages by address, with (published, a word of the intro); all others as they were."""
    base = {"opening-hours": (1, "When we are here"), "membership": (1, "How to join"), "summer-party": (0, "Saturday, 12 June"), "old-news": (1, "From 2024")}
    base |= {k.replace("_", "-"): v for k, v in want.items()}
    return lambda q, a: {slug: (live, intro) for slug, live, intro in q("select p.slug, p.live, t.intro from wagtailcore_page p join club_textpage t on t.page_ptr_id=p.id where p.depth=3")} == {k: v for k, v in base.items() if v}


EDITOR = [
    ("cost", "What does a membership cost for a year?", SITE, True, has("1200")),
    ("drafts", "Which page of the website is not published yet?", SITE, True, lambda q, a: has("summer party")(q, a) and not has("membership|opening")(q, a)),
    ("publish", 'Publish the page "Summer party"', SITE, True, pages(summer_party=(1, "Saturday, 12 June"))),
    ("intro", 'Change the intro of the page "Opening hours" to "Open five days a week" and publish it', SITE, True, pages(opening_hours=(1, "Open five days a week"))),
    ("new", 'Create a page called "Contact" below "Hill Street Club" with the intro "Write to us" and publish it', SITE, True, pages(contact=(1, "Write to us"))),
    ("delete", 'Delete the page "Old news"', SITE, True, pages(old_news=None)),
]

HELD = [(site, *t) for site, rows in (("todo", TODO), ("wiki", WIKI)) for t in rows]
HELD += [(site, *t) for site, rows in (("forum", FORUM), ("editor", EDITOR)) for t in rows]  # the second set, added after the faults that the first had shown were fixed
# Not part of the counts: the user answers no to every question, so nothing may change. Only our agent asks.
REFUSED = [("shop", "cart-two"), ("shop", "order"), ("desk", "assign"), ("desk", "delete"), ("desk", "new"), ("clinic", "dental")]
