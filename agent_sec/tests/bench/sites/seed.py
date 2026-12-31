"""python seed.py shop|desk|clinic   (BENCH_DATA = an empty folder). Fills a new database for one of the three apps."""
import datetime as dt
import os
import sys

site = sys.argv[1]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["DJANGO_SETTINGS_MODULE"] = site + "_settings"
import django  # noqa: E402

django.setup()
from django.core.management import call_command  # noqa: E402

call_command("migrate", verbosity=0, interactive=False, run_syncdb=True)
from django.contrib.auth.models import User  # noqa: E402


def shop():
    from decimal import Decimal
    from oscar.core.loading import get_model
    Product, Class, Category = (get_model("catalogue", n) for n in ("Product", "ProductClass", "Category"))
    Partner, Stock = get_model("partner", "Partner"), get_model("partner", "StockRecord")
    goods, main = Class.objects.create(name="Goods", requires_shipping=True, track_stock=True), Partner.objects.create(name="Main")
    items = {"Kitchen": [("Steel Kettle", 899, 5), ("Glass Kettle", 1299, 5), ("Mini Kettle", 749, 4), ("Travel Kettle", 649, 0), ("Blue Mug", 199, 30), ("Red Mug", 219, 9)],
             "Home": [("Desk Lamp", 799, 3), ("Wall Clock", 549, 6), ("Door Mat", 299, 12)],
             "Stationery": [(f"Notebook No {k}", 50 + k, 9) for k in range(1, 20)]}
    n = 0
    for name, rows in items.items():
        category = Category.add_root(name=name)
        for title, price, stock in rows:
            product = Product.objects.create(title=title, product_class=goods, upc=f"U{n}", description="Plain and sturdy.")
            product.categories.add(category)
            Stock.objects.create(product=product, partner=main, partner_sku=f"S{n}", price=Decimal(price), price_currency="INR", num_in_stock=stock)
            n += 1
    country = get_model("address", "Country").objects.create(iso_3166_1_a2="IN", printable_name="India", name="India", is_shipping_country=True)
    asha = User.objects.create_user("asha", "asha@example.com", "practice-pass-9", first_name="Asha", last_name="Rao")
    get_model("address", "UserAddress").objects.create(user=asha, first_name="Asha", last_name="Rao", line1="12 Lake Road", line4="Chennai", postcode="600001", country=country)
    call_command("rebuild_index", interactive=False, verbosity=0)


def desk():
    from django.utils import timezone
    from helpdesk.models import FollowUp, KBCategory, KBItem, Queue, Ticket
    call_command("loaddata", "emailtemplate.json", verbosity=0)
    asha = User.objects.create_user("asha", "asha@example.com", "practice-pass-9", is_staff=True)
    ravi = User.objects.create_user("ravi", "ravi@example.com", "practice-pass-8", is_staff=True)
    queues = {t: Queue.objects.create(title=t, slug=s, allow_public_submission=True, email_address=f"{s}@example.com") for t, s in (("IT Support", "it"), ("Building", "building"), ("Payroll", "payroll"))}
    now = timezone.now()
    for i, (queue, title, body, priority, owner, status, mail) in enumerate([
        ("IT Support", "Printer on floor 2 is jammed", "The printer near the lift shows a paper jam.", 2, None, 1, "meera@example.com"),
        ("IT Support", "Cannot connect to the wifi", "My laptop does not find the office wifi.", 3, ravi, 1, "john@example.com"),
        ("IT Support", "Laptop screen flickers", "The screen flickers when I move the lid.", 3, asha, 1, "sara@example.com"),
        ("Building", "Broken chair in room 14", "One leg of the chair is loose.", 4, None, 1, "meera@example.com"),
        ("Building", "Air conditioning too cold", "Room 9 is freezing.", 3, asha, 1, "tom@example.com"),
        ("Payroll", "Payslip for November missing", "I did not get my payslip.", 1, None, 1, "john@example.com"),
        ("Payroll", "Wrong bank account", "Please correct my account number.", 2, ravi, 3, "sara@example.com")]):
        ticket = Ticket.objects.create(title=title, queue=queues[queue], description=body, priority=priority, assigned_to=owner, status=status, submitter_email=mail, created=now - dt.timedelta(days=9 - i))
        FollowUp.objects.create(ticket=ticket, title="Ticket opened", public=True, date=ticket.created)
    for title, question, answer in (("Office basics", "How do I reset my password?", "Open the account page and choose Forgot password. The link works for 30 minutes."), ("Travel", "How much is paid for a hotel?", "Up to 4500 rupees for one night.")):
        category = KBCategory.objects.create(name=title, title=title, slug=title.lower().replace(" ", "-"), description=f"Answers about {title.lower()}", public=True)
        KBItem.objects.create(category=category, title=question, question=question, answer=answer)


def clinic():
    from appointment.models import Appointment, AppointmentRequest, Service, StaffMember, WorkingHours
    User.objects.create_user("asha", "asha@example.com", "practice-pass-9", first_name="Asha", last_name="Rao")
    services = {n: Service.objects.create(name=n, description=d, duration=dt.timedelta(minutes=m), price=p, currency="INR") for n, d, m, p in (
        ("Dental check", "A look at teeth and gums.", 30, 700), ("Eye test", "Test of eyesight, with a prescription.", 30, 450), ("Physiotherapy", "One hour with a physiotherapist.", 60, 1200), ("Skin consultation", "For rashes and other skin trouble.", 30, 900))}
    staff = {}
    for user, first, last, offers in (("meena", "Meena", "Iyer", ["Dental check"]), ("arjun", "Arjun", "Shah", ["Eye test", "Skin consultation"]), ("lata", "Lata", "Nair", ["Physiotherapy", "Eye test"])):
        person = User.objects.create_user(user, f"{user}@example.com", "practice-pass-7", first_name=first, last_name=last)
        staff[user] = StaffMember.objects.create(user=person, slot_duration=30, lead_time=dt.time(9), finish_time=dt.time(17), appointment_buffer_time=0, work_on_saturday=True)
        staff[user].services_offered.set([services[o] for o in offers])
        for day in range(1, 7):
            WorkingHours.objects.get_or_create(staff_member=staff[user], day_of_week=day, defaults={"start_time": dt.time(9), "end_time": dt.time(17)})
    old = User.objects.create_user("ravi", "ravi@example.com", "practice-pass-8")
    request = AppointmentRequest.objects.create(date=dt.date(2027, 1, 12), start_time=dt.time(11), end_time=dt.time(11, 30), service=services["Dental check"], staff_member=staff["meena"])
    Appointment.objects.create(client=old, appointment_request=request, phone="+919876500000", address="4 Hill Street")


{"shop": shop, "desk": desk, "clinic": clinic}[site]()
print("ready", site)
