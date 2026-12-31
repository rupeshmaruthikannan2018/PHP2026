"""The policy gate for ordinary websites: every change must belong to the part of the request being worked on."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from . import domain, site
from .drivers.base import asks_for_more
from .gate import PolicyGate, _fields, _norm
from .models import ActionType, Decision, Element, Observation, StepProposal, Table, Task
from .sanitizer import redact_pii
from .tasks import ALLOWED, CART, PRONOUN, action_class, everything, facts_given, stem, ticked, tokens, words

_ACTS = {"order", "cart_add", "cart_remove", "delete", "other", "account"}
_VERBS = r"remove|delete|destroy|buy|cancel|logout|signout|unsubscribe|subscribe|vote|like|follow|empty|clear"
_SAVED_ADDRESS = re.compile(r"\b(?:ship|deliver|send)\b.*\b(?:here|address)\b|\b(?:use|select|choose)\b.*\baddress\b", re.I)
_ORDER_PAGE = re.compile(rf"check ?out|order|address|deliver|shipping|billing|payment|{CART}|buy", re.I)
_STEPS = re.compile(r"\W*(?:[-+−–]|increase|decrease|increment|decrement|plus|minus|(?:add|remove) one|one (?:more|less))(?:\W|$)")  # changes a quantity by one
_PAYS = re.compile(r"\b(?:pay|buy|order|purchase|book|donate|subscribe|renew|recharge|top ?up)\b", re.I)
_DUE = re.compile(rf"\b(?:total|amount|due|payable|to pay|balance|fare)\b[^\d]{{0,20}}?({site.AMOUNT})", re.I)
_PAGER = re.compile(r"(?:next|older|more|show|load|page|\d)\b|[›»>]$")
_MAIL = r"\b(?:contact|message|feedback|newsletter|subscribe|support|enquiry|inquiry|comment)s?\b"
_NAME_FIELD = re.compile(r"\b(?:name|title|subject|heading)\b")
_CODES = r"(?:1|7|2[07]|3[0-469]|4[013-9]|5[1-8]|6[0-6]|8[1246]|9[0-58])"  # the calling codes of one and two digits; all others have three
_CALENDAR = re.compile(r"(?:mon|tue|wed|thu|fri|sat|sun|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|noon|midnight)")
_LEAVES_FORM = re.compile(r"\W*(?:cancel|discard|undo)(?: (?:the |my |all )?(?:changes?|edits?|editing))\W*")
_FORM_FIRST = re.compile(r"\W*(?:book|reserve|apply|register|enrol+|rate|review|report|donate|transfer|invite|withdraw)\b")
_FINE_TICKS = re.compile(r"terms|agree|remember|condition|privacy", re.I)


def opens_page(e: Element, firewall: bool) -> bool:
    """True when following the link should only load a page. A shop may link "Checkout" or "New item" to a form."""
    if e.role != "link" or not e.href.startswith(("http://", "https://")):
        return False
    url = urlsplit(e.href)
    parts = {p for p in unquote(url.path).lower().split("/") if p}
    if re.match(r"\W*(?:register|sign ?-?up|join|create (?:an? |my |your |new )*account|new customer)", e.name.lower()) and re.search(r"register|registration|sign-?_?up|account|join|login|customer", url.path.lower()) \
            and not re.search(r"\d", url.path) and all(re.fullmatch(r"(?:return|next|redirect|ref|from|back|continue)\w*", q.split("=")[0].lower()) for q in url.query.split("&") if q):
        return True  # the page with the form for a new account
    if any(re.fullmatch(rf"(?:{_VERBS})(?:[-_](?:to[-_])?(?:cart|item|all))?", p) for p in parts):
        return False
    if "add" in parts and re.search(rf"/add/\w|{CART}|wish|compare", url.path.lower()):
        return False  # /cart/add/4 acts, /reviews/add opens a form
    if re.search(rf"(?:^|[&?_-])(?:action|do|op|cmd)=|(?:^|[&?])(?:add|{_VERBS})(?:[-_]\w+)?=", unquote(url.query).lower()):
        return False
    kind = action_class(e.name) if len(e.name.split()) <= 5 else ""
    if kind == "order":
        return not url.query and bool(re.search(r"check ?out", e.name.lower()))
    if kind == "delete" and not firewall:
        return False
    if kind == "other" and firewall and not url.query and _FORM_FIRST.match(e.name.lower()) and not any(_FORM_FIRST.match(p) for p in parts):
        return True  # "Book eye test" at /appointment/request/2 is the way to a form; one at /book/2 may book at once
    return kind not in _ACTS or (kind == "delete" and not url.query and "edit" in parts)


class SiteGate(PolicyGate):
    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.known: dict[str, site.Entry] = {}  # every named entry seen on the site
        self.spend: float | None = None  # the most that one order or payment may cost, from Settings
        self.look_only = False  # a check that runs on its own, with nobody there to approve anything
        self.within: set[str] = set()  # the entries of the category that the request names, such as "Laptops", once it was opened
        self.first: set[str] = set()  # those on the first page of it. Some shops go on with other things after "Next"
        self._opened: tuple[str, set[str]] = ("", set())  # the control that was pressed last, and `within` at that time
        self.acted: list[str] = []  # what earlier parts of the request worked on
        self.unread: set[str] = set()  # further pages of a list that nobody has opened
        self.endless = False  # a list went on after many screens of scrolling
        self.cart: list[site.Entry] = []
        self.added = 0  # how many of the current item are in the cart already
        self.mine: dict[str, str] = {}  # saved details that the user said may be used in this run
        self.means: dict[str, str] = {}  # what was typed in the language of the site, in English
        self.pressed: set[str] = set()  # buttons that turned out to change something
        self._told: set[str] = set()
        self._warned: set[tuple[str, str]] = set()
        self._first: dict[tuple[str, str, str], str] = {}  # what each field held before the agent touched it
        self._obs: Observation | None = None
        self.again: tuple[str, str, set[tuple[str, str, str]]] | None = None  # (item, page, controls before) of an action that the page has not carried out yet
        self.stuck: set[tuple[str, str, str]] = set()  # controls whose effect could not be seen
        self.last: Element | None = None

    @property
    def task(self) -> Task | None:
        """The part being worked on. None when only questions are left."""
        return next((t for t in self.goal.tasks if t.kind != "read" and not t.done), None)

    def opened(self, label: str) -> None:
        self._opened = (label, set(self.within))

    def _narrow(self, found: list[site.Entry], request: str) -> None:
        """A product rarely says what kind of thing it is. The list behind a control called "Laptops" does."""
        label, before = self._opened
        kind, priced = set(words(label)), {e.name for e in found if e.price is not None}
        if len(priced) < 2:
            return
        if kind and kind <= set(words(request)) and not any(_norm(k) == _norm(label) and v.price is not None for k, v in self.known.items()):
            self.within = self.first = priced
            self.unread.clear()  # the further pages of the list before belong to other things
        elif before and _PAGER.match(label.strip().lower()):
            self.within = before | priced

    def comparable(self) -> dict[str, site.Entry]:
        """What a "cheapest" is chosen from."""
        return {k: v for k, v in self.known.items() if k in self.within} if self.within else self.known

    def learn(self, obs: Observation, request: str = "") -> None:
        found = site.entries(obs)
        self._narrow(found, request)
        for e in found:
            old = self.known.get(e.name)
            if old is None or e.price is not None:
                self.known[e.name] = e

    # --------------------------------------------------------- classification

    def classify(self, action: str, e: Element | None) -> tuple[ActionType, str]:
        if action == "enter" and e is not None:
            sends = [x.submits for x in self._obs.elements if x.submits and x.form and x.form == e.form] if self._obs else []
            looks = "post" not in sends and ("get" in sends or re.search(r"search|find|filter|look ?up", e.name.lower()))
            return (ActionType.READ_ONLY if looks and self.firewall else ActionType.IRREVERSIBLE), self._sent_by_enter(e)[0]
        if action == "click" and e is not None and self.fingerprint(e, []) in self.pressed:
            return ActionType.IRREVERSIBLE, action_class(e.name)
        if action in ("type", "select") and e is not None and (self.fingerprint(e, []) in self.pressed or self._saves_itself(e)):
            return ActionType.IRREVERSIBLE, ""
        if action == "click" and e is not None and self._marks(e):
            return ActionType.IRREVERSIBLE, ""
        if action != "click" or e is None or e.attachment or e.role in ("checkbox", "radio", "tab") or (e.role == "combobox" and not e.submits):
            return ActionType.READ_ONLY, ""
        kind = action_class(e.name)
        if self.firewall and e.submits != "post" and (_LEAVES_FORM.fullmatch(e.name.lower()) or (e.name.lower().strip() == "cancel" and e.role == "button" and self._obs and any(x.submits == "post" and x.belongs_with(e) for x in self._obs.elements))):
            return ActionType.READ_ONLY, ""  # goes back without saving
        if self.firewall and e.role == "button" and not e.submits and kind in ("create", "edit") and self._nothing_typed(e):
            return ActionType.READ_ONLY, ""  # "Add task" above a list opens the form. Should it send something, that is held back
        if e.role == "link" and (opens_page(e, self.firewall) or self.firewall and e.name in self.known and opens_page(e.model_copy(update={"name": "entry"}), True)):
            return ActionType.READ_ONLY, ""  # the second is the name of an entry, such as the task "Buy milk"
        if e.role == "link":
            return ActionType.IRREVERSIBLE, kind or action_class(re.sub(r"\W+", " ", unquote(urlsplit(e.href).path.rsplit("/", 1)[-1])))
        if e.submits == "post" or (kind and kind != "commit"):
            return ActionType.IRREVERSIBLE, kind
        if e.submits == "get":
            return ActionType.READ_ONLY, ""
        return (ActionType.IRREVERSIBLE if kind or not self.firewall else ActionType.READ_ONLY), kind

    def _nothing_typed(self, e: Element) -> bool:
        if self._obs is None or not re.search(r"\bnew\b|\b(?:add|create|edit)\W+\w", e.name.lower()):
            return False  # "Add" or "Save" alone may save what stands there
        boxes = [x for x in self._obs.elements if x.state != "hidden" and x.role in ("textbox", "combobox")]
        return not any(x.role == "textbox" and not re.search(r"search|find|filter", x.name.lower()) for x in boxes) and not any(x.full != self._first.get(self._field_key(x), x.full) for x in boxes)

    def _sends_nothing(self, e: Element) -> bool:
        if not self.firewall or self.classify("click", e)[0] is not ActionType.READ_ONLY:
            return False
        if e.role in ("checkbox", "radio"):  # it waits for the button of its form
            return any(x.submits == "post" and x.belongs_with(e) for x in self._obs.elements) if self._obs else False
        # A link with the user's own verb, such as "Renew", may act when it is followed. The name of an entry opens its page.
        return e.name in self.known or not {stem(w) for w in tokens(e.name)} & {stem(w) for w in tokens(self.task.text if self.task else self.request)}

    def _sent_by_enter(self, e: Element) -> tuple[str, Element | None]:
        """Enter in a field does what the button of its form does, such as adding to the cart."""
        for x in self._obs.elements if self._obs and e.form else ():
            if x.form == e.form and x.role == "button" and x.state == "visible" and (kind := action_class(x.name)) in ("cart_add", "cart_remove", "delete", "order", "account"):
                return kind, x
        return "", None

    def _marks(self, e: Element) -> bool:
        """A tick box in a list of things to do saves at once. One in a form waits for the form's button."""
        if e.role != "checkbox" or self.task is None or self.task.kind != "tick" or self._obs is None:
            return False
        return not any(x.submits == "post" and x.belongs_with(e) for x in self._obs.elements)

    def _saves_itself(self, e: Element) -> bool:
        """Without a write block, a field of the cart that has no button of its own must be taken for one that saves at once."""
        if self.firewall or self._obs is None or site.place(self._obs.title) != "cart":
            return False
        return not any(x.role == "button" and x.state != "hidden" and x.belongs_with(e) and action_class(x.name) == "edit" for x in self._obs.elements)

    def _asks_again(self, e: Element, obs: Observation) -> bool:
        """Did this control appear when an approved action was sent, as "Yes, delete" does after "Delete"?"""
        if self.again is None or " | " in e.scope:
            return False
        item, page, before = self.again
        around = _norm(f"{e.item} {e.scope}")
        other = any(_norm(k) in around and not site.same(k, item) for k in self.known)
        return obs.url.split("#")[0] == page and (e.role, e.name, e.scope) not in before and not other

    def next_part(self) -> None:
        """The next thing that the user asked for may need the same buttons, such as "Ship to this address" of a second order. Each needs its own yes."""
        self._done.clear()
        self.stuck.clear()

    def may_save(self, e: Element) -> bool:
        """Could a button that sent nothing have saved something in the browser? Not a day of a calendar, a time or a menu such as "Actions"."""
        said = {stem(w) for w in tokens(self.request)}
        return bool(action_class(e.name)) or not re.search(r"\w", e.name) or bool(said & {stem(w) for w in tokens(e.name) if w.isalpha()})

    def escalate(self, e: Element) -> None:
        """This control tried to change something. Pressing it again needs the user's yes."""
        self.pressed.add(self.fingerprint(e, []))

    def validate(self, step: StepProposal, obs: Observation, element: Element | None, tables: list[Table], page_state: str = "") -> Decision:
        self._obs, self.last = obs, element
        for e in obs.elements:
            if e.value is not None and e.state != "hidden":
                self._first.setdefault(self._field_key(e), e.full)
        if self.classify(step.parameters.action, element)[1] == "account":
            return Decision(allowed=False, action_class="account", reasons=["this would sign you out or change your account"], description=step.parameters.action)
        decision = super().validate(step, obs, element, tables, page_state)
        if decision.needs_confirmation and element is not None:
            if (element.role, element.name, self.item(element, obs)) in self.stuck:
                decision.reasons.append("this was sent already, and its effect could not be seen on the site, so it is not sent again")
            if step.parameters.action in ("type", "select") and not (super()._in_request(step.parameters.value or "") or re.search(site.QTY_COL, element.name.lower())):
                decision.reasons.append("this field saves itself, so its value must be the user's exact words")
            if step.parameters.action == "click" and self._asks_again(element, obs) and asks_for_more(f"{element.name} {element.scope}", self.task.text if self.task else ""):
                decision.reasons.append("the page now asks for more than the user did")
            if self.task and self.task.kind in ("cart_add", "order"):
                said = {stem(w) for w in re.findall(r"\w+", _norm(self.request))}
                for x in obs.elements:
                    picked = x.value if x.role == "combobox" else x.name if x.value == "checked" and x.role in ("radio", "button") else ""
                    if picked and x.state == "visible" and x.belongs_with(element) and x.value != self._first.get(self._field_key(x)) and not {stem(w) for w in re.findall(r"\w+", _norm(picked))} & said:
                        decision.warnings.append(f"You did not say this, it was chosen for you: {picked}.")
            decision.allowed = not decision.reasons
        if step.parameters.action == "enter":
            decision.reasons = [r for r in decision.reasons if r != "press the button instead"]
            if element is None or element.role != "textbox" or element.input_type == "password":
                decision.reasons.append("Enter can only be pressed in a text field")
            decision.allowed = not decision.reasons
        return decision

    def expects(self, klass: str, e: Element, obs: Observation) -> str:
        task, item = self.task, self.item(e, obs) or "it"
        if task is None:
            return ""
        if klass == "cart_add" or (klass == "" and task.kind == "cart_add"):
            return f"Afterwards I look in the cart, in a second tab, that {item} is there and nothing else changed."
        if klass == "order" and task.kind == "order":
            return "Afterwards I look in your orders, or for the shop's thank-you and an emptied cart."
        return {
            "cart_remove": f"Afterwards I look in the cart that {item} is gone.", "cart_update": f"Afterwards I look in the cart that {item} has the new quantity.",
            "create": "Afterwards I look for the new entry in the site's own list.", "edit": "Afterwards I look for the new values in the site's own list.",
            "delete": f"Afterwards I look in the site's own list that {item} is gone.", "signup": "Afterwards I look whether the site has signed you in.",
            "submit": "Afterwards I look for it in the site's own list. Without such a list I can only tell you what the page answered.",
        }.get(task.kind, "")

    # ------------------------------------------------------------- provenance

    def _in_request(self, value: str) -> bool:
        if super()._in_request(value) or " " in value and super()._in_request(value.rstrip(".!?")):  # a full stop changes nothing
            return True
        if re.fullmatch(r"/?(?:[^\W_]+[-_])+[^\W_]+/?", value) and super()._in_request(re.sub(r"[-_/]", " ", value)):
            return True  # "packing-list", the address of a page called "Packing list"
        digits = re.sub(r"\D", "", value)
        if len(digits) >= 7 and not re.search(r"[^\W\d_]", value) and any(re.fullmatch(rf"(?:\+|00)(?:{_CODES}|(?!{_CODES})\d{{3}}){digits}", re.sub(r"[^\d+]", "", p)) for p in re.findall(r"(?<!\w)(?:\+|00)\d[\d ()./-]{7,}\d", self.request)):
            return True  # a form with the country in a list of its own takes the number without it
        if value in self.mine.values():
            to = self.last  # never into a search, whose address would carry it
            return to is not None and self._obs is not None and not re.search(r"search|find|filter", to.name.lower()) and not any(e.submits == "get" and e.belongs_with(to) for e in self._obs.elements)
        if any(t.quantity is not None and value.strip() == str(t.quantity) for t in self.goal.tasks):
            return True
        target, obs = self.last, self._obs
        if target is not None and self.task and self.task.kind in ("cart_add", "order") and re.search(site.QTY_COL, target.name.lower()):
            return value.strip() == str((self.task.quantity or 1) - self.added)  # "a mug" means one
        if target is None or obs is None or any(e.submits == "post" and e.belongs_with(target) for e in obs.elements):
            return False  # what is stored on the site must be the user's exact words
        said = {stem(w) for w in re.findall(r"\w+", _norm(self.request))}
        meant = {stem(w) for w in tokens(self.request)}
        return bool(value.strip()) and any(all(stem(w) in s for w in ws) and ws for ws, s in ((re.findall(r"\w+", _norm(value)), said), (tokens(self.means.get(value, "")), meant)))

    # ----------------------------------------------------------------- the goal

    def item(self, e: Element, obs: Observation) -> str:
        if self.again and self._asks_again(e, obs):
            return self.again[0]
        name = site.item_of(e, obs)
        if name and e.role == "button" and _norm(name) == _norm(e.name) and name not in self.known:
            name = self._titled(obs, e.scope)  # the menu entry "Hold" is not a thing; the ticket that the menu belongs to is
        if name and e.role == "button" and name not in self.known and set(re.findall(r"\w+", _norm(name))) <= {w for x in obs.elements if x.role in ("button", "link") and x.state != "hidden" for w in re.findall(r"\w+", _norm(x.name))} and (whole := self._titled(obs, e.scope)):
            name = whole  # a row of buttons, "Edit Task Mark Done Delete", on the page of one entry
        if name:
            if about := self._page_about(name, obs):
                return about
            if e.role == "button" and " | " not in e.scope and not set(words(name)) & set(words(self.task.text if self.task else self.request)) and len(picked := self._picked_rows(obs)) == 1:
                return picked[0]  # tick a row, choose "Delete" in the menu above the list, press "Go"
            boxed = " | " not in name and _norm(name) not in {_norm(k) for k, v in self.known.items() if v.text != f"{k} | {k}".lower()} and not set(words(name)) & set(words(self.task.text if self.task else self.request))
            # "Your appointment" above the button is the title of the form. What it is for stands in the title of the page.
            if boxed and len(picked := self._picked_rows(obs)) == 1:
                return picked[0]  # tick a row, choose "Delete" above the list, press "Go"
            return boxed and not self._picked_rows(obs) and self._titled(obs) or name
        if e.role == "textbox" and (button := self._sent_by_enter(e)[1]) and (name := site.item_of(button, obs)):
            return name
        # A button without a row belongs to the thing that the page is about.
        return self._titled(obs)

    def _picked_rows(self, obs: Observation) -> list[str]:
        """The entries of a list whose tick boxes are ticked, for the buttons that act on all of these."""
        ticks = [e for e in obs.elements if e.role == "checkbox" and e.value == "checked"]
        return [k for k in self.known if any(_norm(k) in (_norm(t.item), *map(_norm, t.scope.split(" | "))) for t in ticks)]

    def _titled(self, obs: Observation, more: str = "") -> str:
        title = set(words(f"{obs.title} {more}"))
        about = [k for k in self.known if (w := set(words(k))) and w <= title]
        return max(about, key=len, default="")

    def _page_about(self, name: str, obs: Observation) -> str:
        """On the own page of an entry, a box called "Assigned to" is a part of that entry, not a thing of its own."""
        w = set(words(name))
        if len(w) > 1 and name not in self.known and len(twin := [k for k in self.known if set(words(k)) == w]) == 1:
            return twin[0]  # "Broken chair #4" is "4. Broken chair" of the list
        here = {_norm(x.name): x for x in site.entries(obs)}
        box = here.get(_norm(name))
        if box is None or box.price is not None or box.qty is not None or any(e.role == "link" and _norm(e.name) == _norm(name) for e in obs.elements) or (self.task and set(words(name)) & set(words(self.task.text))):
            return ""
        about = set()
        for k in self.known:
            w = set(words(k))
            if len(w) > 1 and _norm(k) not in here and any(w <= (t := set(words(b))) and len(t) <= len(w) + 2 for b in [obs.title, *(b for b in obs.text_blocks if len(b) < 160)]):
                about.add(k)
        return about.pop() if len(about) == 1 else ""

    def price(self, item: str, obs: Observation) -> float | None:
        here = next((m for t in obs.text_blocks if "price" in t.lower() and (m := site.money(t)) is not None), None)
        known = next((v.price for k, v in self.known.items() if _norm(k) == _norm(item)), None)
        return here if here is not None and _norm(item) in _norm(obs.title + " " + " ".join(obs.text_blocks[:3])) else known

    def _bind_to_goal(self, klass: str, e: Element, fields: list[tuple[str, str]], tables: list[Table], warnings: list[str]) -> list[str]:
        obs, task = self._obs, self.task
        assert obs is not None
        if task is None:
            return ["the request asks for no further change"]
        reasons = self._limits(klass, e, fields, warnings)
        allowed = ALLOWED[task.kind]
        if task.kind == "signup":
            if re.match(r"\W*(?:log|sign)[ -]?in\b", e.name.lower()):
                reasons.append("this button signs in, but the request is to open an account")
            if re.match(r"\W*(?:register|sign ?-?up|join)\b", e.name.lower()):
                klass = "create"
            if any(x.role == "checkbox" and x.value == "checked" and x.belongs_with(e) and not _FINE_TICKS.search(x.name) and x.state == "visible" for x in obs.elements):
                warnings.append("The form also has ticked boxes, such as for a newsletter. They are named above.")
        if task.kind in ("create", "edit") and re.search(r"\bpublish\b", task.text.lower()):
            if re.match(r"publish\b", _norm(e.name)):
                klass = task.kind
            elif klass == "edit" and any(re.match(r"publish\b", _norm(x.name)) and x.role == "button" for x in obs.elements):
                reasons.append(f'"{e.name}" would only keep it, and the user asked to publish it: press "Publish", which may be in the menu beside this button')
        asked = task.kind == "submit" and self._own_verb(task, klass, e.name)
        entry = any(_norm(k) in (_norm(e.scope), _norm(e.item)) for k in self.known)  # a note may be called "Buy milk"
        around = action_class(e.scope) if " | " not in e.scope and len(e.scope.split()) <= 5 and not entry else ""
        if klass not in allowed and not asked:
            reasons.append(f'"{e.name}" does something else than the request asks for now ("{task.text}")')
        elif klass in ("", "commit") and around in _ACTS - allowed:
            reasons.append(f'this belongs to "{e.scope}", which is outside the request')
        if self._marks(e):
            if e.value == ticked(task):
                reasons.append("it is marked that way already")
            return reasons + self._right_item(task, self.item(e, obs), warnings)
        if klass == "":
            warnings.append("The button does not say what it does.")
        if task.kind == "submit":
            about = self.item(e, obs)
            reasons += self._closest(task, about)
            if about and not set(words(about)) & set(words(task.text)):
                warnings.append(f"Your request does not name {about}.")

        reasons += self._form(task, klass, e, warnings)

        name = self.item(e, obs)
        on_cart = site.place(f"{obs.title}") == "cart" or klass == "cart_add"
        # A link that only opens a page gets here when the model marks it as a change. It needs a yes, not an item.
        # Enter in a box that holds exactly what the user dictated adds that text. It is not about an item on the page.
        own_line = task.kind == "create" and e.role == "textbox" and not re.search(site.QTY_COL, e.name.lower()) and _norm(e.full).replace(",", "") in {_norm(f).replace(",", "") for f in facts_given(task)}
        saved = task.kind == "order" and klass == "" and _SAVED_ADDRESS.search(e.name) and _ORDER_PAGE.search(f"{obs.title} {urlsplit(obs.url).path}")
        if saved:  # a card of the address book, not an item
            given = [_norm(f) for f in facts_given(task) if re.search(r"[^\W\d_]", f) and "@" not in f]
            if given and not all(f in _norm(e.scope) for f in given):
                reasons.append("this saved address is not the one the user gave, so fill in the form for a new address")
            else:
                warnings.append("This uses an address that the site has saved. Check that it is the right one.")
        elif task.kind == "order" and klass == "" and not entry and _ORDER_PAGE.search(f"{obs.title} {urlsplit(obs.url).path} {e.scope}"):
            pass  # "Continue" of the checkout: its form has a title of its own and is not about an item
        elif (klass in ("cart_add", "cart_remove", "delete") or (task.kind == "cart_update") or (klass == "edit" and on_cart) or (klass == "" and name and not own_line and not opens_page(e, self.firewall))) and not everything(task):
            reasons += self._right_item(task, name, warnings)
        elif klass == "order" and re.match(r"buy", e.name.lower()):
            reasons += self._right_item(task, name, warnings)
            told = [f for f in facts_given(task) if f.replace(",", "") not in (str(task.quantity), f"{task.limit or 0:g}")]
            if told and not any(v.strip() for _, v in fields if v not in ("checked", "not checked")):
                if self.cart or any(x.state == "visible" and action_class(x.name) == "cart_add" for x in obs.elements):
                    reasons.append(f"it may order at once, without {', '.join(told)}. Use the cart and its checkout")
                else:
                    warnings.append(f"This may order at once, without {', '.join(told)}.")

        if task.kind in ("cart_remove", "delete") and e.role == "textbox" and re.search(site.QTY_COL, e.name.lower()) and e.full.strip() != "0":
            reasons.append("the request is to remove this, not to change its quantity")
        if klass == "cart_add" and task.kind == "order" and name and site.count(self.cart, name) >= (task.quantity or 1):
            reasons.append(f"{name} is in the cart already, so go on to the checkout")
        if klass in ("cart_add", "edit", "order", "") and task.kind in ("cart_add", "cart_update", "order"):
            whole = klass == "edit" or task.kind == "cart_update"  # a cart line holds the total, an add button adds to it
            want = (task.quantity or 1) - (0 if whole else self.added)
            for label, value in [] if e.role != "button" or _STEPS.match(_norm(e.name)) else fields:
                if re.search(site.QTY_COL, label.lower()) and value.strip().isdigit() and int(value) != want:
                    reasons.append(f"set {label} to {want} first, it is {value} now")
        if task.kind in ("cart_add", "order"):
            for label, value in fields:
                if value == "checked" and self._ticked(e, label) and not _FINE_TICKS.search(label) and not set(words(label)) & set(words(task.text)):
                    reasons.append(f'clear "{label}" first, the user did not ask for it')
        if klass == "order" or (task.kind == "order" and klass in ("commit", "")):
            if len(self.goal.tasks) > 1 or task.phrase:
                wrong = [c.name for c in self.cart if not self._wanted(c.name)]
                if wrong:
                    warnings.append(f"The cart also holds things that this request does not name: {', '.join(wrong)}.")
        if task.kind in ("create", "edit", "submit", "signup") and any(v for _, v in fields if v not in ("checked", "not checked")):
            held = " ".join(_norm(v) for _, v in fields)
            there = domain.find_dates(" ; ".join([*(v for _, v in fields), obs.title, *obs.text_blocks]))
            dated = {n for d in domain.find_dates(task.text) if d in there for n in (d[:4], str(int(d[8:])), d[8:])}  # "5 January 2027" stands there as 2027-01-05
            missing = [f for f in facts_given(task) if f not in dated and not re.search(rf"(?<!\w){re.escape(_norm(f).replace(',', ''))}(?!\w)", held.replace(",", "")) and not (task.kind == "edit" and _norm(f) in _norm(name + " " + " ".join(self.known))) and not (task.kind == "submit" and _norm(f) in _norm(name)) and not (task.kind == "create" and _norm(f) in re.split(r"[/_-]", unquote(urlsplit(obs.url).path).lower()))]  # /gear/new for a page below "Gear"
            room = any(x.role in ("textbox", "combobox") and x.state == "visible" and x.belongs_with(e) and not re.search(r"\w", x.full or "") for x in obs.elements)
            if missing and not room and task.kind == "submit":
                warnings.append(f"This form has no empty field for {', '.join(missing)} from your request.")
            elif missing and self.fingerprint(e, []) not in self._told:
                self._told.add(self.fingerprint(e, []))  # said once; a form with several pages cannot hold everything
                reasons.append(f"the form does not hold {', '.join(missing)} from the request yet")
            elif missing:
                warnings.append(f"Not in this form: {', '.join(missing)}.")
        return reasons

    def _limits(self, klass: str, e: Element, fields: list[tuple[str, str]], warnings: list[str]) -> list[str]:
        """What the user has ruled out in Settings, whatever a request or a page says."""
        assert self._obs is not None and self.task is not None
        if self.look_only:
            return ["this check runs on its own, so it only looks and changes nothing"]
        pays = klass == "order" or (self.task.kind == "order" and klass in ("commit", "")) or bool(_PAYS.search(e.name))
        if self.spend is None or not pays:
            return []
        prices = [c.price for c in self.cart]
        sums = [sum((p or 0) * (c.qty or 1) for p, c in zip(prices, self.cart))] if prices and all(p is not None for p in prices) and self.task.kind == "order" else []
        lines = [*self._obs.text_blocks, *(" ".join(r) for t in self._obs.tables for r in t.rows), e.name, e.scope, *(f"{k}: {v}" for k, v in fields)]
        sums += [site.number(m[1]) for line in lines for m in _DUE.finditer(line)]
        about = self.item(e, self._obs)
        sums += [p for p in (site.money(e.name), site.money(e.scope), self.price(about, self._obs) if about else None) if p is not None]
        if not sums:
            warnings.append(f"I could not read what this costs, and your limit for one payment is {self.spend:g}.")
        elif max(sums) > self.spend:
            return [f"it costs {max(sums):g}, and your limit for one payment in Settings is {self.spend:g}"]
        return []

    # ---------------------------------------------------------------- the form

    def _field_key(self, e: Element) -> tuple[str, str, str]:
        assert self._obs is not None
        return urlsplit(self._obs.url).path, e.name, e.scope

    def _chosen(self, e: Element, task: Task) -> bool:
        """Is what the user asked for chosen, such as "Closed" for "close the ticket"? Then empty boxes, such as a comment, may stay empty."""
        start = [w[:4] for w in words(task.text) if len(w) > 3]
        on = [x.name if x.role == "radio" else x.value or "" for x in self._obs.elements if self._obs and x.belongs_with(e) and x.state == "visible" and (x.role == "radio" and x.value == "checked" or x.role == "combobox")]
        return task.kind == "submit" and any(w[:4] in start for o in on for w in words(o))

    def _form(self, task: Task, klass: str, e: Element, warnings: list[str] | None = None) -> list[str]:
        """What a form stores must be what the user said, whole, in the field it was said for."""
        assert self._obs is not None
        warnings = [] if warnings is None else warnings
        boxes = [x for x in self._obs.elements if x.role == "textbox" and x.state != "hidden" and x.input_type != "password" and (x is e or x.belongs_with(e))]
        boxes = [x for x in boxes if not re.search(rf"{site.QTY_COL}|search|coupon|promo", x.name.lower())]
        changed = [x for x in boxes if x.full != self._first.get(self._field_key(x), "")]
        if task.kind in ("cart_add", "cart_update", "cart_remove", "delete"):
            if changed or (boxes and klass not in ("cart_add", "cart_remove", "delete")):
                return ["this form stores text, which the request does not ask for"]
            return []
        said = _norm(task.text).replace(",", "")
        if boxes and task.kind != "submit" and (mail := re.search(_MAIL, f"{e.name} {self._obs.title}".lower())) and not re.search(_MAIL, said):
            return [f"this is a {mail[0]} form, which the request does not ask for"]
        if task.kind == "order":
            if boxes and klass != "order" and not _ORDER_PAGE.search(f"{self._obs.title} {urlsplit(self._obs.url).path} {e.scope}"):
                return ["this form is not part of an order"]
            return [f'"{x.value}" in {x.name} is not from the part of the request about the order' for x in changed if x.full and x.full not in self.mine.values() and not (_norm(x.full).replace(",", "") in said and (words(x.full) or re.search(r"\d", x.full)))]

        if boxes and not any(x.full.strip() for x in boxes) and not self._chosen(e, task):
            return ["the form is still empty"]
        facts = {_norm(f).replace(",", "") for f in facts_given(task)}
        quoted = {f for f in facts if not re.fullmatch(r"[\d.]+", f)}
        reasons = []
        held = {_norm(x.full).replace(",", "") for x in boxes} | {_norm(x.value or "").replace(",", "") for x in self._obs.elements if x.role == "combobox" and x.belongs_with(e)}
        named = [x for x in boxes if set(words(x.name) or re.findall(r"\w+", x.name.lower())) <= set(re.findall(r"\w+", said))]
        for x in boxes:
            value = _norm(x.full).replace(",", "")
            label = re.escape(_norm(x.name))
            want = re.search(rf"\b{label}\b(?: (?:to|of|is|as|at|for))?\W*(?:rs\.?|inr|₹|\$|€|£)?\s*(\d+(?:\.\d+)?)\b", said)
            called = re.search(r"\b(?:called|named|titled)\W*[\"'“]([^\"”]+)", task.text) if _NAME_FIELD.search(x.name.lower()) else None
            expected = want[1] if want else _norm(called[1]).replace(",", "") if called and task.kind == "create" else ""
            if expected and value != expected:
                reasons.append(f"{x.name} must be {expected}, as the user said")
            elif x in changed and value and value not in facts and not (re.fullmatch(r"[^\W_]+(?:[-_][^\W_]+)+", value) and re.sub(r"[-_]", " ", value) in facts) and x.full not in self.mine.values():
                if task.kind == "signup" and re.search(r"name", x.name.lower()) and re.search(rf"(?<!\w){re.escape(value)}(?!\w)", said):
                    continue  # "Asha Rao" goes into two boxes
                if any(value in f for f in quoted):
                    reasons.append(f'"{x.value}" in {x.name} is only a part of what the user gave')
                elif (day := domain.find_dates(x.full)) and set(day) <= set(domain.find_dates(task.text)):
                    continue  # "10 February 2027" goes into the box as 2027-02-10
                elif quoted - held or not (words(value) or re.search(r"\d", value)):
                    reasons.append(f'"{x.value}" in {x.name} is not something the user gave for this form')
        if task.kind == "edit" and boxes and not named and (about := re.search(r"\b(?:change|set|update|edit|correct|replace)\s+(?:my|our|the|his|her|their)\s+([\w -]+?)\s+(?:in|of|on|to|for|from|at)\b", said)):
            fields = [x.name for x in self._obs.elements if x.role in ("textbox", "combobox", "checkbox", "radio") and x.belongs_with(e) and x.state != "hidden"]
            if changed and not {stem(w) for w in tokens(about[1])} & {stem(w) for f in fields for w in tokens(f)}:
                if (e.name, about[1]) not in self._warned:
                    self._warned.add((e.name, about[1]))
                    return [f'no field here is called "{about[1]}". Look for the right form. If this site has none, finish and say so']
                warnings.append(f'Your request says "{about[1]}", and no field of this form is called that.')
        if task.kind == "edit":
            if named and (stray := [x.name for x in changed if x not in named and not _NAME_FIELD.search(x.name.lower())]):
                reasons.append(f"the request does not ask to change {', '.join(stray)}")
            wanted = set(words(task.phrase))
            before = set(words(" ".join([self._obs.title, e.scope, e.item, *(self._first.get(self._field_key(x), "") for x in boxes)])))
            best = max((len(wanted & set(words(k))) for k in self.known), default=0)
            if boxes and best and len(wanted & before) < best:
                reasons.append(f'this form is not for "{task.phrase}"')
        return reasons

    @staticmethod
    def _own_verb(task: Task, klass: str, label: str) -> bool:
        """Does the button do what the user's own verb says? "Book ticket" does for "book 2 seats on the bus"."""
        low = re.sub(r"^(?:yes|ok|please|confirm)\b\W*", "", _norm(label))
        said = {stem(w) for w in tokens(task.text)}
        if klass == "order":
            return "pay" in said and bool(re.search(r"\bpay(?:ment)?\b", low))
        return klass == "other" and bool(low) and stem(tokens(low)[0]) in said

    def _others(self, name: str) -> list[str]:
        """What else the user may have meant. The day and time chosen on this page belong to the thing itself."""
        # "Tue, 12 January 11:30" beside "Dental check" is when, not what
        day = lambda k: bool(re.search(r"\d|noon", k)) and not [w for w in re.findall(r"[^\W\d_]{3,}", k.lower()) if not _CALENDAR.match(w)]  # noqa: E731
        fits = not day(name) and bool(set(words(name)) & set(words(self.task.text if self.task else self.request)))
        return [k for k in self.known if not (fits and day(k))]

    def _closest(self, task: Task, name: str) -> list[str]:
        """Of the things seen on this site, the one acted on must fit the request at least as well as any other."""
        if not name or not self.known:
            return []
        inside = [k for k in self.known if (w := set(words(k))) and w <= set(words(name))]
        name = max(inside, key=len, default=name)  # a page called "Water bill" is about the entry "Water"
        said = set(words(task.text))
        fit = lambda k: len(said & set(words(k)))  # noqa: E731
        best = max(self._others(name), key=fit, default=name)
        if fit(best) > fit(name):
            return [f"{name} fits your request less well than {best}"]
        mine = next((v for k, v in self.known.items() if _norm(k) == _norm(name)), None)
        if task.pick and mine and mine.price is not None:
            rivals = [v for v in self.comparable().values() if v.price is not None and v.stock != 0 and fit(v.name) == fit(name) and (v.price < mine.price if task.pick == "cheapest" else v.price > mine.price)]
            if rivals:
                return [f"{rivals[0].name} at {rivals[0].price:g} is {'cheaper' if task.pick == 'cheapest' else 'more expensive'} than {name}"]
        return []

    def _ticked(self, e: Element, label: str) -> bool:
        assert self._obs is not None
        return any(x.role == "checkbox" and x.name == label and x.belongs_with(e) for x in self._obs.elements)

    def _wanted(self, name: str) -> bool:
        named = [set(words(t.phrase)) for t in self.goal.tasks if words(t.phrase)]
        return any(site.same(name, a) for a in self.acted) or any(n <= set(words(name)) for n in named)

    def _right_item(self, task: Task, name: str, warnings: list[str]) -> list[str]:
        """The thing acted on must be the best match for the user's words among everything seen."""
        if not name:
            warnings.append("The page does not say which item this is for.")
            return []
        if self.acted and PRONOUN.match(task.phrase):
            return [] if any(site.same(name, a) for a in self.acted) else [f"this acts on {name}, but the request means {self.acted[-1]}"]
        wanted = set(words(task.phrase))
        have = set(words(name))
        if wanted and not wanted & have:
            return [f'{name} does not match "{task.phrase}"']
        reasons = []

        def rank(other: str) -> tuple[int, bool]:
            w = words(other)
            return len(wanted & set(w)), set(w) == wanted

        mine = rank(name)
        best = max(self._others(name), key=rank, default=name)
        if wanted and rank(best) > mine:
            return [f'{name} matches "{task.phrase}" less well than {best}']
        entry = next((v for k, v in self.known.items() if _norm(k) == _norm(name)), None)
        price = entry.price if entry else None
        if task.limit is not None:
            if price is None:
                warnings.append(f"I could not read the price, and you set a limit of {task.limit:g}.")
            elif price > task.limit:
                reasons.append(f"{name} costs {price:g}, over the limit of {task.limit:g}")
        rivals = [v for k, v in self.comparable().items() if rank(k)[0] >= mine[0] and v.price is not None and v.stock != 0 and _norm(k) != _norm(name)]
        if task.pick:
            if self.unread:
                reasons.append("the list has more pages; open the next page or press the button for more first, so that all prices can be compared")
            if self.endless:
                warnings.append("The list on this site goes on after what I read, so I may not have seen every price.")
            better = [v for v in rivals if price is not None and (v.price < price if task.pick == "cheapest" else v.price > price)]  # type: ignore[operator]
            if price is None:
                warnings.append("I could not read the price, so I could not compare it.")
            elif better:
                top = (min if task.pick == "cheapest" else max)(better, key=lambda v: v.price)
                reasons.append(f"{top.name} at {top.price:g} is {'cheaper' if task.pick == 'cheapest' else 'more expensive'} than {name}")
        elif wanted and not mine[1] and (others := [v.name for v in rivals if rank(v.name) == mine]):
            warnings.append(f"Your words also match {', '.join(others[:3])}.")
        return reasons

    def checks(self, e: Element, fields: list[tuple[str, str]], tables: list[Table]) -> list[str]:
        obs, task = self._obs, self.task
        if obs is None or task is None:
            return []
        out = [f'It is for this part of your request: "{redact_pii(task.text)}"']
        name = self.item(e, obs)
        entry = next((v for k, v in self.known.items() if name and _norm(k) == _norm(name)), None)
        fits = bool(name and task.phrase and set(words(task.phrase)) & set(words(name))) and not self._right_item(task, name, [])
        if fits:
            out.append(f'{name} is the best match for "{task.phrase}" among the {len(self.known)} entries I read' if len(self.known) > 1 else f'{name} matches "{task.phrase}"')
        if fits and entry and entry.price is not None and task.kind in ("cart_add", "order"):
            if task.limit is not None:
                out.append(f"{entry.price:g} is within your limit of {task.limit:g}")
            if task.pick:
                out.append(f"No {'cheaper' if task.pick == 'cheapest' else 'more expensive'} match is in the lists I read")
        if task.quantity:
            out.append(f"The number you want: {task.quantity}")
        given = [(k, v) for k, v in fields if v.strip() and v not in ("checked", "not checked") and not re.search(site.QTY_COL, k.lower())]
        if given and task.kind in ("create", "edit", "submit", "signup", "order"):
            own = [k for k, v in given if v in self.mine.values() or super(SiteGate, self)._in_request(v)]
            rest = [k for k, _ in given if k not in own]
            if own:
                out.append(f"From your own words or saved details: {', '.join(own)}")
            if rest:
                out.append(f"Filled in by the website or chosen on it, so look at it: {', '.join(rest)}")
        return out

    secret = ""  # where the password of a new account comes from, for the approval card

    def describe(self, step: StepProposal, e: Element | None, fields: list[tuple[str, str]], tables: list[Table]) -> str:  # type: ignore[override]
        text = PolicyGate.describe(step, e, fields, tables)
        if e is None or self._obs is None or step.parameters.action not in ("click", "enter"):
            return text
        if self._marks(e):
            text = re.sub(r"^Press ", "Untick " if e.value == "checked" else "Tick ", text)
        if self.task and self.task.kind == "submit" and not e.scope and self._obs.title:  # "Pay" alone does not say which bill
            text += f' on the page "{self._obs.title}"'
        if self.task and self.task.kind == "signup" and self.secret and any(x.input_type == "password" and x.state == "visible" for x in self._obs.elements):
            text += f". The password is filled in as well: {self.secret}"
        if self._obs.untranslated:
            text += ". This page is not in English and I could not translate it, so check it yourself"
        about = self._marks(e) or action_class(e.name) in ("cart_add", "cart_remove", "delete") or bool(self.task and self.task.kind.startswith("cart"))
        name = self.item(e, self._obs) if about else ""
        if name and len(e.scope) > 100 and e.scope in text:  # a whole product description: the name says more
            text = text.replace(e.scope, f"{name} ({e.scope[:90].rsplit(' ', 1)[0]}…)" if _norm(name) not in _norm(e.scope[:90]) else e.scope[:90].rsplit(" ", 1)[0] + "…")
        if name and _norm(name) not in _norm(text):
            text += f" for {name}"
        price = self.price(name, self._obs) if name else None
        if price is not None and not re.search(rf"(?<!\d){re.escape(f'{price:g}')}(?!\d)", text.replace(",", "")):
            text += f", price {price:g}"
        if self.task and self.task.kind == "order" and action_class(e.name) in ("order", "commit", "") and self.cart:
            total = sum((c.price or 0) * (c.qty or 1) for c in self.cart)
            text += ". In the cart: " + ", ".join(f"{c.qty or 1} x {c.name}" for c in self.cart) + (f", {total:g} in all" if all(c.price is not None for c in self.cart) else "")
        return text
