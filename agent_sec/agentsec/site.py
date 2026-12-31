"""Reads an ordinary website's own lists, and compares them before and after a change.

A site's messages ("Added to cart!") are never used as proof. Proof is an entry that appeared in,
changed in or left the cart, the orders or another list, read again in a second tab.
"""

from __future__ import annotations

import asyncio
import re
from collections import Counter
from dataclasses import dataclass, field

from . import domain
from .drivers.base import Driver, DriverError
from .models import Element, Observation, Table, Task
from .sanitizer import PRIVATE, REDACTED, Sanitizer, fold
from .tasks import AMOUNT, CART, MARK, action_class, everything, number, stem, ticked, tokens, words

NAME_COL = r"\b(?:name|title|product|item|entry|description|task|subject|note|article)s?\b"
PRICE_COL = r"\b(?:price|cost|mrp|rate|amount)\b"
QTY_COL = r"\b(?:quantity|qty|units|count)\b"
STOCK_COL = r"\b(?:stock|available|availability|inventory|left)\b"
MONEY = re.compile(rf"{MARK}\s*({AMOUNT})|(?<![\d.,])({AMOUNT})\s*{MARK}(?!\.?\s*\d)", re.I)
_IDEAS = re.compile(r"recommend|also (?:like|bought|viewed)|recently|popular|related|similar|suggest|inspired|sponsored|you may|trending|deals", re.I)
_SUMS = re.compile(r"\b(?:total|sub-?total|shipping|delivery|tax|gst|vat|discount|savings|voucher|coupon)\b", re.I)
_PLACES = [
    ("cart", rf"\b{CART}\b"),
    ("orders", r"\b(?:orders?|purchases|order history)\b"),
    ("list", r"\b(?:items?|products?|catalogu?e|inventory|listings?|lists?|dashboard|entries|records|posts|notes|tasks|to-?dos?|messages|bookings|submissions|requests|tickets|comments|reviews|manage|appointments|reservations|trips|journeys|applications|complaints|cases|loans|payments|receipts|bills|invoices|transactions|subscriptions|history)\b|^(?:my|your) (?!account|profile|details|settings|password|name|address)[a-z]+"),
]
MAX_PLACES = 7


def norm(text: str) -> str:
    return " ".join(fold(text).split())


def money(text: str) -> float | None:
    m = MONEY.search(text)
    return number(m[1] or m[2]) if m else None


def column(t: Table, pattern: str) -> int | None:
    return next((i for i, h in enumerate(t.headers) if re.search(pattern, h.lower())), None)


@dataclass
class Entry:
    name: str
    text: str
    qty: int | None = None
    price: float | None = None
    stock: int | None = None
    shown: str = ""  # for people: without the labels of buttons
    tick: str = ""  # state of its checkbox
    held: bool = False  # has a quantity or a remove button, as the lines of a cart do
    cells: dict[str, str] = field(default_factory=dict)


def _cell(row: list[str], i: int | None) -> str:
    return row[i] if i is not None and i < len(row) else ""


def _amount(row: list[str], name: str, count: str) -> str:
    """The number between - and + buttons, which stands there without a word that says what it is."""
    text = MONEY.sub(" ", (count or " | ".join(c for c in row if c != name)).replace(name, " "))
    found = re.findall(r"(?<![\w.,/-])(?:[-−–]\s?)?(\d{1,3})(?![\w.,/%])" + ("" if count else r"(?!\s?[A-Za-z]|[-–][A-Za-z])"), text)
    # "2 Dishwasher safe mug with a handle": some carts put the amount before the description. "5 left" is no amount.
    first = re.match(r"\s*(\d{1,3})\s+(?!(?:left|in stock|available|sold|reviews?|ratings?|stars?)\b)(?=(?:[^\W\d_]\S*\s+){3})", text)
    return found[0] if len(found) == 1 else first[1] if first and not found else ""


def row_name(t: Table, row: list[str]) -> str:
    named = _cell(row, column(t, NAME_COL))
    if re.search(r"[^\W\d_]{2}", named):
        return named
    worded = [c for c in row if re.search(r"[^\W\d_]{2}", c) and money(c) is None and not action_class(c)]
    # A column without a title, or with the same words in every row ("View bill"), holds a control or a state.
    own = [c for i, c in enumerate(row) if c in worded and (i >= len(t.headers) or t.headers[i].strip()) and not (len(t.rows) > 1 and all(_cell(r, i) == c for r in t.rows))]
    worded = own or worded
    return max(worded, key=len, default="")


_NO_ENTRIES = re.compile(r"\W*(?:(?:there are|you have) )?no (?:[^\W\d_]+ ){0,3}(?:match\w*|found|yet|available|results?|entries|records?|data|to (?:show|display))\b", re.I)  # "No tickets match your selection"
_AGO = re.compile(r"\b(?:(?:\d+|an?|one|a few|less than a) (?:second|sec|minute|min|hour|hr|day|week|month|year)s?(?:,? (?:and )?\d+ \w+)? ago|just now)\b", re.I)  # changes on its own


def _titled_so(t: Table, row: list[str], name: str, obs: Observation) -> bool:
    """A task may be called "Buy milk". Then it stands once, under the heading of its column, while "Remove" is on every row or under none."""
    at = row.index(name) if name in row else -1
    return t.headers[-1:] != ["details"] and 0 <= at < len(t.headers) and bool(t.headers[at].strip()) and len(name.split()) > 1 and sum(e.name == name for e in obs.elements) == 1


def entries(obs: Observation) -> list[Entry]:
    """Every row or card on the page, with the amounts the page gives for it."""
    out = []
    fields = [e for e in obs.elements if e.state != "hidden" and e.value is not None and re.search(QTY_COL, e.name.lower())]
    pressed = {e.name for e in obs.elements if e.role in ("link", "button")}
    closed = [e for e in obs.elements if e.state == "disabled" and action_class(e.name) in ("cart_add", "order")]
    boxes = [e for e in obs.elements if e.state != "hidden" and e.role == "checkbox" and e.value]
    removers = [e for e in obs.elements if e.state != "hidden" and action_class(e.name) in ("delete", "cart_remove")]
    for t in obs.tables:
        if _IDEAS.search(t.title):
            continue
        for row in t.rows:
            name, text = row_name(t, row), " | ".join(c for c in row if c)
            name = name or next((c for h, c in zip(t.headers, row) if c and re.search(r"\b(?:order|booking|ticket|invoice|receipt|reference)\b", h.lower())), "")  # a line of figures only
            if not name or REDACTED in name or _NO_ENTRIES.match(name) or re.search(r"\b\d+ (?:to|-|–) \d+ of \d+\b", name) or (name in pressed and action_class(name) and not _titled_so(t, row, name, obs)):  # a "Remove" link is no entry
                continue
            if all(norm(c) == norm(name) for c in row if c) and any(e.name == name and e.role == "button" for e in obs.elements):
                continue  # "Hold" in a menu
            if (b := " ".join(norm(e.name) for e in obs.elements if e.role == "button" and e.state != "hidden" and e.item == name)) and norm(name) == b:
                continue  # a row of buttons, "Edit Task Mark Done Delete"
            if t.headers[-1:] == ["details"] and norm(row[-1]) == norm(name) and any(e.name == name and e.role in ("textbox", "combobox") for e in obs.elements):
                continue  # an empty field and its label, such as a filter above the list
            count, price, stock = _cell(row, column(t, QTY_COL)), _cell(row, column(t, PRICE_COL)), _cell(row, column(t, STOCK_COL))
            typed = next((e.value for e in fields if norm(name) in norm(f"{e.item} {e.scope}")), "") or ""
            said = re.search(r"\b(?:quantity|qty)\b\s*[:x]?\s*(\d+)|(?<![\w.])[x×]\s?(\d+)\b|\b(\d+)\s?[x×](?!\w)", text.lower())
            amount = typed if typed.strip().isdigit() else count if count.strip().isdigit() else next((g for g in said.groups() if g), "") if said else ""
            mine = any(norm(name) in norm(f"{e.item} {e.scope}") for e in removers)
            if not amount and mine and not re.search(r"\d", stock):
                amount = _amount([c for c in row if c != price or not price], name, count)
            held = re.search(r"\b(?:in )?(?:stock|available)\b\D{0,3}(\d+)", text.lower())
            left = re.search(r"\d+", stock) or (held and re.search(r"\d+", held[0]))
            gone = re.search(r"\b(?:out of stock|sold out|unavailable)\b", text.lower()) or any(norm(name) in norm(f"{e.item} {e.scope}") for e in closed)
            out.append(Entry(
                name=name, text=norm(_AGO.sub("", text)), tick=next((e.value or "" for e in boxes if norm(name) in norm(f"{e.item} {e.scope} {e.name}")), ""), shown=" | ".join(c for c in row if c and (c == name or not action_class(c))) if t.headers[-1:] != ["details"] else row[-1], qty=int(amount) if amount.strip().isdigit() else None,
                held=amount.strip().isdigit() or mine,
                price=money(text) if not re.search(r"\d", price) else money(price) or number(re.search(AMOUNT, price)[0]),  # type: ignore[index]
                stock=0 if gone else int(left[0]) if left else None, cells={h.lower(): c for h, c in zip(t.headers, row)},
            ))
    return out


def item_of(e: Element, obs: Observation) -> str:
    """Name of the thing a control belongs to."""
    if e.item:
        return e.item
    parts = e.scope.split(" | ")
    for t in obs.tables:
        for row in t.rows:
            name = row_name(t, row)
            if name in parts and len(set(parts) & set(row)) >= len(set(parts)) - 1:  # the control's own cell reads differently
                return name
    if e.scope and " | " not in e.scope:
        return e.scope
    return ""


def place(label: str) -> str:
    return next((kind for kind, rx in _PLACES if re.search(rx, label.lower())), "")


@dataclass
class Page:
    kind: str
    title: str
    entries: list[Entry]
    texts: list[str]


class State:
    """The site's lists at one moment, by address."""

    def __init__(self, pages: dict[str, Page] | None = None):
        self.pages = pages or {}
        self.locked: list[str] = []  # pages that ask for a sign-in

    def of(self, *kinds: str) -> list[Entry]:
        """Entries of one kind of page. The same list may be shown at several addresses; the fullest one counts."""
        found = [p.entries for p in self.pages.values() if p.kind in kinds]
        if "cart" in kinds:  # totals, shipping costs and the page's own title are not things in the cart
            found = [[e for e in f if e.held] or [e for e in f if not _SUMS.search(e.name) and (e.price is not None or place(e.name) != "cart")] for f in found]
        return max(found, key=len, default=[])

    def has(self, *kinds: str) -> bool:
        return any(p.kind in kinds for p in self.pages.values())

    def dump(self) -> dict:
        return {url: {"kind": p.kind, "title": p.title, "entries": [vars(e) for e in p.entries], "texts": []} for url, p in self.pages.items()}

    @classmethod
    def load(cls, data: dict) -> "State":
        return cls({url: Page(p["kind"], p["title"], [Entry(**e) for e in p["entries"]], []) for url, p in data.items()})


async def read_state(view: Driver, sanitizer: Sanitizer, places: dict[str, str], empty: set[str], patient: bool = False) -> State:
    """Open each known list in the second tab and read it. `empty` holds pages that had no list even after a wait."""
    state = State()
    for url, kind in list(places.items())[:MAX_PLACES]:
        try:
            await view.goto(url)
            raw = await view.snapshot()
            if not raw.tables and not raw.login_required and (patient or url not in empty):
                await asyncio.sleep(1.5)  # lists that a script fills in
                raw = await view.snapshot()
                if not raw.tables:
                    empty.add(url)
        except DriverError:
            continue
        if raw.login_required or raw.status in (401, 440):
            state.locked.append(url)
            continue
        if raw.status >= 400:
            continue
        obs = await sanitizer.run(raw)
        state.pages[url] = Page(kind, obs.title, entries(obs), obs.text_blocks)
    return state


# --------------------------------------------------------------------- compare


@dataclass
class Result:
    """verdict: done, partial (more steps are needed), none (nothing changed), wrong, unknown."""

    verdict: str
    evidence: str


def same(a: str, b: str) -> bool:
    a, b = norm(a), norm(b)
    return bool(a and b) and (a == b or a in b or b in a)


def count(found: list[Entry], name: str) -> int:
    return sum(e.qty if e.qty is not None else 1 for e in found if same(e.name, name))


def cart(state: State) -> dict[str, int]:
    out: Counter[str] = Counter()
    for e in state.of("cart"):
        out[e.name] += e.qty if e.qty is not None else 1
    return dict(out)


def changed(before: State, after: State) -> str:
    """The cart or the orders differ although nothing was approved."""
    for kind, label in (("cart", "cart"), ("orders", "orders")):
        if before.has(kind) and after.has(kind):
            old, new = (sorted((e.name, e.qty) if kind == "cart" else (e.text, None) for e in s.of(kind)) for s in (before, after))
            if [(a, b or 0) for a, b in old] != [(a, b or 0) for a, b in new]:
                return label
    return ""


def _value_in(value: str, text: str) -> bool:
    plain = lambda s: re.sub(r"(?<=\d),(?=\d)", "", norm(s))  # noqa: E731
    return bool(re.search(rf"(?<![\w.]){re.escape(plain(value))}(?:\.0+)?(?![\w]|\.\d)", plain(text)))


def _labels(text: str) -> set[str]:
    return {stem(w) for w in tokens(text) if not w.isdigit()}


def _same_day(a: str, b: str) -> bool:
    """2027-01-15 and 01/15/2027 are one day."""
    parts = [sorted(int(n) for n in re.findall(r"\d+", s)) if re.fullmatch(r"\W*\d{1,4}\D\d{1,2}\D\d{1,4}\W*", s) else [] for s in (a, b)]
    return bool(parts[0]) and parts[0] == parts[1] or bool(d := domain.find_dates(a)) and d == domain.find_dates(b)


def _mismatch(entry: Entry, values: list[tuple[str, str]]) -> str:
    """A field of the form whose own column in the list shows something else."""
    for name, value in values:
        if not re.search(r"\w", value):
            continue  # "------" is the empty choice of a list
        want = _labels(name)
        for header, cell in entry.cells.items():
            if _same_day(value, cell) or tokens(value) == tokens(cell) != []:
                continue
            if header != "details" and cell and not PRIVATE.search(cell) and want & _labels(header) and not _value_in(value, cell) and not (len(set(tokens(value))) > 1 and set(tokens(cell)) and set(tokens(cell)) <= set(tokens(value)) and re.match(r"\W*\d+\W+[^\W\d]", value)):  # "2" for the choice "2. High"
                return f"{name} is {cell} instead of {value}"
    return ""


def _follows(task: Task, item: str, values: list[tuple[str, str]], before: State, after: State) -> Result | None:
    """What a request such as "renew my loan" or "pay the bill" did to the site's lists: a line that is new, changed or gone."""
    said = {w for w in words(task.text)}
    given = [v for n, v in values if len(v) > 2 and v not in ("checked", "not checked")]
    silent = ""
    # The line of the ticket itself says more than a counter, "6 Tickets", that went down as well.
    for u, page in sorted(after.pages.items(), key=lambda p: not (item and any(same(e.name, item) for e in p[1].entries))):
        if u not in before.pages or page.kind != "list":
            continue
        old, new = (Counter(e.text for e in s.pages[u].entries) for s in (before, after))
        fresh = [e for e in page.entries if new[e.text] > old[e.text]]
        gone = [e for e in before.pages[u].entries if old[e.text] > new[e.text]]
        about = lambda e: same(e.name, item) or bool(said & set(words(e.text))) or any(_value_in(v, e.text) for v in given)  # noqa: E731
        for e in sorted(fresh, key=lambda e: not (item and same(e.name, item))):
            if about(e):
                if bad := _mismatch(e, [(n, v) for n, v in values if v and v not in ("checked", "not checked")]):
                    return Result("wrong", f"the entry was saved with different details: {bad}")
                return Result("done", f"the list shows {e.shown}")
        if gone and not fresh and item and all(same(e.name, item) for e in gone):
            return Result("done", f"{item} is no longer in the list")
        roots = {w[:4] for w in tokens(task.text) if len(w) > 3}
        if not fresh and not gone and re.match(r"(?:my|your)\b", norm(page.title)) and {w[:4] for w in tokens(page.title.split(" - ")[0]) if len(w) > 3} & roots:
            silent = page.title.split(" - ")[0]
    return Result("none", f'the page "{silent}" shows no new entry') if silent else None


def check(kind: str, task: Task, item: str, values: list[tuple[str, str]], before: State, after: State, price: float | None = None) -> Result:
    """Did the approved change, and only that, happen? `before` is from just before this part was started."""
    if kind in ("cart_add", "cart_remove", "cart_update"):
        if not after.has("cart"):
            return Result("unknown", "I found no cart page that I can read")
        old, new = cart(before), cart(after)
        now = count(after.of("cart"), item)
        delta = now - count(before.of("cart"), item)
        extra = [f"{n} ({new.get(n, 0) - old.get(n, 0):+d})" for n in dict.fromkeys([*old, *new]) if not same(n, item) and new.get(n, 0) != old.get(n, 0)]
        if kind == "cart_add":
            want = task.quantity or 1
            if delta <= 0:
                return Result("wrong", f"{item} is not in the cart, but this changed instead: {', '.join(extra)}") if extra else Result("none", f"the cart does not show {item} as added")
            if extra:
                return Result("wrong", f"{item} is in the cart, but the site also changed {', '.join(extra)}, which you did not ask for")
            charged = next((e.price for e in after.of("cart") if same(e.name, item)), None)
            if price is not None and charged is not None and charged not in (price, price * now):
                return Result("wrong", f"{item} is in the cart at {charged:g}, but its page said {price:g}")
            if delta < want:
                return Result("partial", f"the cart has {now} of {item}, and {want} were asked for")
            if delta > want and not before.has("cart"):
                return Result("unknown", f"the cart shows {now} of {item}. I had not seen the cart before this, so I cannot tell how many were in it already")
            if delta > want:
                return Result("wrong", f"the site put {delta} of {item} in the cart instead of {want}")
            return Result("done", f"the cart shows {now} of {item}" + (f" at {charged:g}" if charged is not None else ""))
        if kind == "cart_update":
            if extra:
                return Result("wrong", f"the site also changed {', '.join(extra)}")
            if task.quantity is not None and now == task.quantity:
                return Result("done", f"the cart shows {now} of {item}")
            nearer = task.quantity is not None and (now - delta < now < task.quantity or task.quantity < now < now - delta)
            return Result("none" if delta == 0 else "partial" if nearer else "wrong", f"the cart shows {now} of {item}" + (f", and {task.quantity} were asked for" if nearer else ""))
        if everything(task):
            return Result("done", "the cart is empty") if not new else Result("partial" if len(new) < len(old) else "none", f"the cart still has {', '.join(new)}")
        if extra:
            return Result("wrong", f"the site also changed {', '.join(extra)}")
        left = max(0, count(before.of("cart"), item) - task.quantity) if task.quantity else 0
        if now <= left < now - delta:
            return Result("done", f"{item} is no longer in the cart" if not now else f"the cart shows {now} of {item}")
        return Result("none", f"the cart still shows {now} of {item}")

    if kind == "order":
        if not after.has("orders"):
            return Result("unknown", "I found no page with your orders that I can read")
        if not before.has("orders"):
            return Result("unknown", "I had not seen your orders before this one, so I cannot tell which is new")
        old = Counter(e.text for e in before.of("orders"))
        fresh = [e for e in after.of("orders") if not old[e.text]]
        fresh = [e for e in fresh if e.cells and "details" not in e.cells] or fresh  # lines of the table of orders, if there is one
        if len(fresh) > 1:
            return Result("wrong", f"the site recorded {len(fresh)} orders instead of one: {'; '.join(e.shown for e in fresh[:3])}")
        return Result("done", f"your orders show a new one: {fresh[0].shown}") if fresh else Result("none", "your orders show no new order")

    if kind == "signup":
        return Result("unknown", "an account may have been opened. Try to sign in with it")

    # Lists: compare each address that was read both times.
    shared = [u for u in after.pages if u in before.pages and after.pages[u].kind == "list"]
    if kind == "delete":
        seen = False
        for u in shared:
            old, new = (Counter(e.name for e in s.pages[u].entries) for s in (before, after))
            had = sum(n for name, n in old.items() if same(name, item))
            if not had:
                continue
            seen = True
            gone = had - sum(n for name, n in new.items() if same(name, item))
            lost = [name for name in old if not same(name, item) and not new[name]]
            if lost:
                return Result("wrong", f"the site deleted {', '.join(lost)}" + (f" as well as {item}" if gone > 0 else f" instead of {item}"))
            if gone > 0:
                return Result("done", f"{item} is no longer in the list" if gone == had else f"one of {had} entries named {item} is gone")
        return Result("none", f"{item} is still in the list") if seen else Result("unknown", f"I found no list that shows {item}")

    if kind == "tick":
        found = [(b, a) for u in shared for b in before.pages[u].entries for a in after.pages[u].entries if a.name == b.name and a.tick and b.tick]
        if other := [a.name for b, a in found if a.tick != b.tick and not same(a.name, item)]:
            return Result("wrong", f"the site also changed {', '.join(dict.fromkeys(other))}")
        mine = [a for _, a in found if same(a.name, item)]
        if not mine:  # some lists have a button "Done" instead, and show what is done elsewhere
            for u in shared:
                old, new = (Counter(e.text for e in s.pages[u].entries if same(e.name, item)) for s in (before, after))
                rest = [Counter(e.name for e in s.pages[u].entries if not same(e.name, item)) for s in (before, after)]
                if lost := [n for n in rest[0] if not rest[1][n]]:
                    return Result("wrong", f"the site also took {', '.join(lost)} out of the list")
                if old and not new:
                    return Result("done", f"{item} is no longer in the list of what is left to do")
                if fresh := [t for t in new if not old[t]]:
                    return Result("done", f"the list shows {fresh[0]}")
            return Result("unknown", f"I found no list that shows {item} with a tick box")
        shown = "marked as done" if mine[0].tick == "checked" else "not marked as done"
        return Result("done" if mine[0].tick == ticked(task) else "none", f"the list shows {item} {shown}")

    if kind == "submit" and (found := _follows(task, item, values, before, after)):
        return found
    if not any(v for _, v in values):
        return Result("unknown", "the site's lists show no change") if kind == "submit" else Result("none", "that only opened another page")
    values = [(n, v) for n, v in values if v and v not in ("checked", "not checked")]
    if not values:
        return Result("unknown", "the form held nothing that I could look for in the site's lists")
    key = next((v for n, v in values if re.search(NAME_COL, n.lower())), None) or max((v for _, v in values), key=len)
    result = None
    for u in [u for u in after.pages if after.pages[u].kind == "list"]:
        known = u in before.pages
        old = Counter(e.text for e in before.pages[u].entries) if known else Counter()
        fresh = [e for e in after.pages[u].entries if not old[e.text] and _value_in(key, e.text)]
        if not fresh or (not known and kind != "submit"):
            continue
        if kind == "create" and len(fresh) > 1:
            return Result("wrong", f"the site saved {len(fresh)} entries named {key} instead of one")
        if bad := _mismatch(fresh[0], values):
            return Result("wrong", f"the entry was saved with different details: {bad}")
        result = Result("done", f"the list shows {fresh[0].shown}")
    if result:
        return result
    long = max((v for _, v in values), key=len)
    if len(long) >= 8:  # comments and reviews are often plain text, not a list
        for u, page in after.pages.items():
            old = " ".join(before.pages[u].texts) if u in before.pages else ""
            if (u in before.pages or kind == "submit") and _value_in(long, " ".join(page.texts)) and not _value_in(long, old):
                return Result("done", f'the page "{page.title}" now shows "{long[:80]}"')
    if kind == "submit" or not any(before.pages[u].entries or after.pages[u].entries for u in shared):
        return Result("unknown", "the site shows no list where I could check it")
    twins = [e for u in shared for e in after.pages[u].entries if _value_in(key, e.text)]
    if kind == "create" and any(sum(e.text == t.text for e in after.pages[u].entries) > sum(e.text == t.text for e in before.pages[u].entries) for u in shared for t in twins):
        return Result("done", f"the list shows one more {key}")
    return Result("none", f"no list shows {key} with the new details" if kind == "edit" else f"no list shows a new entry for {key}")
