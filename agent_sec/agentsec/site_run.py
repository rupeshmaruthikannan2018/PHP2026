"""A run on an ordinary website. The loop, the approvals and the tokens are those of `Run`; what counts
as the goal, as a record and as "done" comes from the parts of the request."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from collections import Counter
from urllib.parse import unquote, urlsplit

from . import domain, site
from .drivers.base import NOISE, DriverError
from .executor import page_state
from .gate import _fields
from .language import Reader, foreign, understood
from .models import ActionType, Decision, Element, Goal, Observation, StepProposal, Task, Verdict, canonical_hash
from .runner import Run, Stop, _echo
from .sanitizer import REDACTED, detect, with_earlier
from .site import Result, State
from .site_gate import SiteGate, opens_page
from .tasks import ALLOWED, action_class, everything, facts_given, plan, stem, tokens, words
from .vault import origin_of, twins
from .verifier import _NEVER, SessionLost

VERDICTS = {"done": Verdict.APPLIED, "partial": Verdict.APPLIED, "none": Verdict.NOT_APPLIED, "wrong": Verdict.INDETERMINATE, "unknown": Verdict.INDETERMINATE}
_ACCOUNT = re.compile(r"(?:my |your )?(?:account|profile)\b|(?:log|sign)[ -]?in\b", re.I)
_COMPLAINT = re.compile(r"\b(?:required|error|invalid|must|missing|please|cannot|not (?:valid|allowed)|oops|failed|wrong)\b", re.I)
_THANKS = re.compile(r"\b(?:success(?:fully)?|thank(?:s| you)|confirmed|booked)\b(?!.*\b(?:error|failed|invalid|not|required|wrong)\b)", re.I | re.S)  # "Successfully booked. Please check your email"
_CHOOSE = re.compile(r"\b(?:select|choose|pick)\b|\brequired\b|\bmissing\b", re.I)
_FACT = re.compile(r"\d+(?:[.,:]\d+)*(?:[kmb](?![a-z]))?")


def _facts(line: str) -> list[str]:
    """A pattern for each figure in a line. One inside a word, such as "i7" or "8gb", also counts when that whole word is there."""
    out = []
    for m in _FACT.finditer(line):
        whole = re.search(r"\w*$", line[: m.start()])[0] + m[0] + re.match(r"\w*", line[m.end() :])[0]  # type: ignore[index]
        out.append(rf"(?:(?<![\w.])|(?<=\bv)){re.escape(m[0])}(?:\.0+)?(?!\w|\.\d)" + (rf"|(?<!\w){re.escape(whole)}(?!\w)" if whole != m[0] else ""))
    return out
_LOADS = re.compile(r"pagin|\bby[-_]?(?:cat|tag|type|brand|name|price|date|id|page)|categor|search|quer(?:y|ies)\b|list|catalog|product|item|orders?\b|cart|basket|filter|feed|results?\b|browse|find|fetch|load|get|read|view|details?\b|data\b|page|table|grid", re.I)
_SEARCHES = re.compile(r"pagin|\bby[-_]?(?:cat|tag|type|brand|name|price|date|id|page)|categor|search|quer(?:y|ies)\b|catalog|results?\b|browse", re.I)
_CART_BUTTON = re.compile(rf"\W*(?:(?:my|your|view|show|open|go to|see|shopping) )*{site.CART}\b(?:\W*(?:is |\d+ ?)?(?:empty|items?|products?|link|icon|button)?)\W*\d*\W*$", re.I)  # not "Empty cart"
_MORE = re.compile(r"(?:load|show|view|see) more(?: \w+)?$|more (?:results|products|items)$", re.I)
_NOTHING = re.compile(r"\W*(?:(?:sorry|unfortunately)\W+)?(?:no\b|none\b|nothing\b|0 |zero\b|there (?:is|are|were) (?:no|none|nothing)\b|(?:i|we) (?:found|see) (?:no|nothing)\b|(?:i|we) (?:could|did|can)(?: not|n't|not) find\b)", re.I)
_EMPTY = re.compile(r"\b(?:no|0|zero|without) (?:\w+ ){0,3}(?:results?|match(?:es|ing)?|items?|products?|entries|found)\b|\bnothing\b|\bnot found\b|did(?: not|n't) match|\bempty\b", re.I)
_JUDGE = re.compile(r"\b(?:why|best|better|worth|recommend\w*|suggest\w*|should|advi[cs]e|compare|comparison|differen\w+|explain|summar\w+|about|opinion|pros|cons|review|translate|mean(?:s|ing)?|describe)\b", re.I)
_TIME = re.compile(r"(?:[01]?\d|2[0-3])(?:[:.][0-5]\d(?:\s*[ap]\.?m\.?)?|\s*(?:[ap]\.?m\.?|uhr|h))|noon|midnight", re.I)
_STATE = re.compile(r"\b(?:completed|finished|closed|resolved|paid|unpaid|open|overdue|pending|archived|cancelled|canceled|delivered|shipped|expired|active|inactive|upcoming|past|deleted|published|drafts?)\b")
_MORE_PAGES = "the list has more pages; open the next page first"
_WROTE = re.compile(r"\b(?:wrote|written|write|said|says?|comment(?:s|ed)?|repl(?:y|ies|ied)|answer(?:s|ed)|mention(?:s|ed)?)\b", re.I)
_YES_NO = re.compile(r"\W*(?:is|are|was|were|do|does|did|can|could|has|have|will|would)\b", re.I)
_CANNOT = re.compile(r"\b(?:can(?:not|'t| not)|could(?: not|n't)|unable to|impossible to) (?:be )?(?:determin|find|found|see|tell|confirm|verif|access|identif|locat|check)\w*|\b(?:does|do|did|is|are)(?: not|n't) (?:currently )?(?:show|display|list|state|say|specify|mention|provide|shown|listed|displayed|given)\w*", re.I)
_RECEIVED = re.compile(r"\b(?:thank(?:s| you)|sent|received|success\w*|submitted|subscribed|booked|reserved|registered|posted|confirmed|saved|we will|we'll)\b", re.I)
_VERSION = re.compile(r"\d+(?:\.\d+)+")
_VERSIONED = re.compile(r"[^\W\d][\w+-]*?[-_ ]?v?\d+(?:\.\d+)+[\w.+-]*")
_ASKING = re.compile(r"latest|newest|current|recent|stable|versions?|releases?|packages?|librar(?:y|ies)|numbers?|names?|called|much|many")
_COMMON = set("there total current site website costs cost price priced has have with from they them these those item items product products entries entry list your cart rupees left each only".split())


def start(**kw) -> Run:
    """The right kind of run for this request and address."""
    from .ps11 import PortalRun
    from .request import take_login

    general = PortalRun.find(kw["portal_url"]) is None and plan(kw.get("meaning") or take_login(kw["request"].strip())[0])
    return SiteRun(**kw) if general else Run(**kw)


async def prepare(**kw) -> Run:
    """The same, after a model has put a request that the rules cannot read into plain English."""
    if kw.get("meaning") is None:
        kw["meaning"] = await understood(kw["planner"], kw["request"])
    return start(**kw)


def make_password() -> str:
    """16 characters with every kind that sites ask for."""
    kinds = ["ABCDEFGHJKLMNPQRSTUVWXYZ", "abcdefghijkmnpqrstuvwxyz", "23456789", "@#!"]
    text = [secrets.choice(k) for k in kinds] + [secrets.choice("".join(kinds[:3])) for _ in range(12)]
    secrets.SystemRandom().shuffle(text)
    return "".join(text)


class SiteRun(Run):
    said_newer = False
    gate: SiteGate
    before: State  # type: ignore[assignment]

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.driver.linger = 0.7
        self.sanitizer.number = True
        self.sanitizer.own = [f for t in self.goal.tasks for f in facts_given(t) if len(f) > 5 and " " in f and f in self.request]
        self.before = State()  # the records as last read
        self.base = State()  # the records when the current part of the request began
        self.places: dict[str, str] = {}
        self.looked: set[str] = set()
        self.accounts: list[str] = []  # pages that may lead to the orders, when no link does
        self.new_login: str | None = None  # handle of the login that a new account gets
        self.new_user = self._password = ""
        self.made_password = self.stored = False
        self.locked: set[str] = set()
        self.empty: set[str] = set()
        self.unclear: list[Task] = []
        self.item = ""
        self.price: float | None = None
        self.values: list[tuple[str, str]] = []
        self.doing = ""
        self.told: set[str] = set()  # items whose page asked for a choice, such as a size
        self.complaint = ""  # what the page said was wrong with a form
        self.open = False  # was something sent whose outcome is not known yet?
        self.touched = False  # has the current part already sent something?
        self.clicked: tuple[Element, str] | None = None
        self.buttons: list[Element] = []
        self.visited: set[str] = set()
        self.in_cart: list[str] = []  # what the cart held when the order was sent
        self.trail: list[str] = []  # pages in the order they were last seen
        self.page_says: list[str] = []
        self.refused_finish = 0
        self.looked_for_cart: set[str] = set()
        self.scrolled: set[str] = set()  # pages whose growing lists were read to the end
        self.asked_loading: set[str] = set()  # addresses that the user was asked about, or that cannot be told apart
        self.shut = ""  # why a page of this site stayed without content
        self.answer = ""
        self.backed: list[list[str]] = []  # address, title and line of the page behind each line of the answer
        self.unshown = ""  # a name in the question that nothing behind the answer mentions
        self.old_pages: set[str] = set()  # addresses that were open before the last approved change
        self.pages_on = 0  # how many forms one change has gone through
        self.unheaded = ""  # the answer without headings that nothing backs up
        self.unmatched: list[str] = []  # lines of the last answer that no entry of the site backs up
        self.turned = 0  # pages of a list that were opened without asking the model
        self.said: dict[str, tuple[str, list[str]]] = {}  # texts by page, for questions whose answer stands on two pages
        self.read: dict[str, list[str]] = {}  # entries by page, for requests that ask for a list

    def _make_reader(self) -> Reader:
        return Reader(self.sanitizer, self.interpreter)

    def _make_goal(self) -> Goal:
        goal = plan(self.meaning or self.request)
        assert goal is not None
        return goal

    def _make_gate(self) -> SiteGate:
        gate = self._gate()
        gate.mine = _allowed_details(self.vault.details(), self.meaning or self.request, self.goal)
        return gate

    def _hide(self, text: str) -> str:
        """Saved details go to the model by name only."""
        for name, value in sorted(self.gate.mine.items(), key=lambda x: -len(x[1])):
            if len(value) > 1:
                text = re.sub(rf"(?<!\w){re.escape(value)}(?!\w)", lambda _: f"{{{{{name}}}}}", text)  # noqa: B023
        return text

    def _reveal(self, text: str) -> str:
        named = {k.lower(): v for k, v in self.gate.mine.items()}
        return re.sub(r"\{\{\s*([^{}]+?)\s*\}\}", lambda m: named.get(m[1].lower(), m[0]), text)

    def _log(self, step: str, action_type: str, result: str, **extra) -> None:
        if isinstance(extra.get("value"), str) and self.gate.mine:
            extra["value"] = self._hide(extra["value"])
        super()._log(step, action_type, result, **extra)

    def _gate(self) -> SiteGate:
        return SiteGate(self.run_id, f"{self.request}\n{self.meaning}".strip(), self.goal, self.journal, self.driver.firewall)

    # ----------------------------------------------------------------- wording

    def _done_so_far(self) -> str:
        done = [t.done for t in self.goal.tasks if t.done]
        return f" I checked on the site: {'; '.join(done)}." if done else ""

    def _uncertain(self, text: str) -> str:
        text = _site_words(text) + self._done_so_far() + self.shut
        if self.open:
            return text + " An action had already been sent, and its outcome is not known. Check the site before trying again."
        if self.no_change:
            text += f" The last action was sent, but the site's own lists show no change: {self.no_change}."
            if self.complaint:
                text += f' The page says: "{self.complaint}"'
        return text

    def _earlier(self) -> str:
        return self._done_so_far() or " Nothing was changed."

    async def _report(self, work) -> dict:
        async def reworded():
            try:
                await work
            except Stop as s:
                raise Stop(s.done, s.summary if s.done else _site_words(s.summary), s.settles) from None

        try:
            report = await super()._report(reworded())
        finally:
            work.close()
            self.vault.revoke(self.new_login)
        opened = next((t for t in self.goal.tasks if t.kind == "signup"), None)
        if opened and self.stored and not opened.done and self.no_change:
            self.vault.forget(self.portal_url)  # no account, so no login
            self.on_event({"type": "logins", "logins": self.vault.origins()})
        return report

    # ------------------------------------------------------------- the records

    @property
    def _uses_lists(self) -> bool:
        return any(t.kind in ("create", "edit", "tick", "delete", "submit") for t in self.goal.tasks)

    def _note_places(self, obs: Observation) -> None:
        """Remember where this site keeps its cart, orders and lists."""
        nouns = {stem(w) for t in self.goal.tasks for w in tokens(t.text) if len(w) > 3}
        lists = self._uses_lists
        here = obs.url.split("#")[0]
        if lists and here not in self.places and not site.place(obs.title) in ("cart", "orders") and site.entries(obs) and self.driver.inside(here):
            old = [u for u, k in self.places.items() if k == "list"]
            if len(old) >= 4:
                del self.places[old[0]]
            self.places[here] = "list"
        for e in sorted(obs.elements, key=lambda e: e.state == "hidden"):  # a folded menu may hold the only link to the cart
            label = re.sub(r"[\d()\[\]]+", " ", e.name).strip()
            url = e.href.split("#")[0]
            if not e.href.startswith("http") or e.state == "disabled" or e.attachment or len(label.split()) > 4:
                continue
            if _ACCOUNT.match(label) and url not in self.accounts and len(self.accounts) < 4 and self.driver.inside(url):
                self.accounts.append(url)
            if _NEVER.search(label):
                continue
            kind = site.place(label)
            if not kind or url in self.places or not self.driver.inside(url) or not opens_page(e.model_copy(update={"role": "link"}), self.driver.firewall) or action_class(label) in ("create", "edit"):
                continue
            if e.state == "hidden" and kind != "cart" and kind != "orders":
                continue
            named = bool({w[:4] for w in nouns} & {w[:4] for w in tokens(label) if len(w) > 3})
            if kind == "list" and not (lists and (named or re.search(r"\b(?:my|your|manage|dashboard)\b", label.lower()))):
                continue
            if sum(k == kind for k in self.places.values()) < ((5 if named else 3) if kind == "list" else 1):
                self.places[url] = kind

    def _readable(self) -> dict[str, str]:
        """The cart and the orders first, because they are what may never change on its own."""
        return dict(sorted(((u, k) for u, k in self.places.items() if u not in self.locked), key=lambda x: x[1] == "list"))

    async def _state(self, patient: bool = False) -> State:  # type: ignore[override]
        if self.view is None:
            self.view = await self.driver.verifier_view()
        if not self.seen:
            raw = await self.driver.snapshot()
            if not raw.login_required:
                self._note_places(await self.reader.run(raw))
        await self._find_orders()
        await self._find_cart()
        while True:
            state = await site.read_state(self.view, self.reader, self._readable(), self.empty, patient)
            if not state.locked:
                wants = any(t.kind.startswith("cart") or t.kind == "order" for t in self.goal.tasks)
                bare = wants and any(k == "cart" and u in state.pages and not state.pages[u].entries for u, k in self._readable().items())
                if bare and await self._ask_loading(False):
                    self.empty.clear()
                    continue
                return state
            if not self._login_for(state.locked[0]):
                self.locked |= set(state.locked)  # readable only after a sign-in, and no login is saved
                return state
            await self._sign_in_at(state.locked[0])

    async def _find_cart(self) -> None:
        """Shops built as one page open the cart from a button that has no address. The second tab presses it, where nothing can be sent, and sees where it leads."""
        if not self.seen or "cart" in self.places.values() or not any(t.kind.startswith("cart") or t.kind == "order" for t in self.goal.tasks):
            return
        assert self.view is not None
        here = self.seen[-1].url.split("#")[0]
        fits = lambda e: e.state == "visible" and e.role in ("button", "link") and _CART_BUTTON.match(e.name) and (not e.href.startswith("http") or e.href.split("#")[0] == here) and not e.submits  # noqa: E731
        if here in self.looked_for_cart or not any(fits(e) for e in self.seen[-1].elements):
            return
        self.looked_for_cart.add(here)
        try:
            await self.view.goto(here)
            button = next((e for e in (await self.view.snapshot()).elements if fits(e)), None)
            if button and await self.view.execute_read_only("click", button, None) == "ok":
                url = (await self.view.address()).split("#")[0]
                if url != here and self.view.inside(url):
                    self.places[url] = "cart"
        except site.DriverError:
            pass  # the run says that it found no cart

    def _login_for(self, url: str) -> bool:
        home = self._at_home(url)
        if home and self.creds is None:
            self.creds = self.vault.lease(url, self.login)
        other = None if home else self.vault.lease(url)
        self.vault.revoke(other)
        return (self.creds if home else other) is not None

    async def _find_orders(self) -> None:
        """Many shops link the order history only from the account page, and that page only after the sign-in.
        The way there also signs in where a login is saved, so that a cart is the user's own and not a visitor's."""
        kinds = {t.kind for t in self.goal.tasks}
        own = any(k.startswith("cart") or k in ("create", "edit", "delete", "submit") for k in kinds)  # a review or an entry is the user's own too
        if "order" not in kinds and not (own and self.accounts and self._login_for(self.accounts[0])):
            return
        for url in self.accounts:  # grows while it is read
            if "orders" in self.places.values():
                return
            if url in self.looked or not opens_page(Element(role="link", name="Account", href=url), self.driver.firewall):
                continue
            self.looked.add(url)
            try:
                await self.view.goto(url)
                raw = await self.view.snapshot()
                if raw.login_required:
                    if not self._login_for(url):
                        continue
                    await self._sign_in_at(url)
                    if not kinds & {"order"} and not any(k.startswith("cart") for k in kinds):
                        return
                    await self.view.goto(url)
                    raw = await self.view.snapshot()
            except site.DriverError:
                continue
            if not raw.login_required and raw.status < 400:
                self._note_places(await self.reader.run(raw))

    def _at_home(self, url: str) -> bool:
        return twins(origin_of(self.portal_url), origin_of(url))

    async def _sign_in(self) -> None:
        """A login is only entered at the address it was saved for, also when the shop has its cart at another one."""
        now = await self.driver.snapshot()
        at = now.url if now.login_required else self.driver.portal_url
        if self._at_home(at):
            return await super()._sign_in()
        handle = self.vault.lease(at)
        if handle is None:
            raise Stop(False, self._uncertain(f"The sign-in of this site is at {origin_of(at)}. I only enter a login at the address it was saved for. Save it for that address too, under Settings, Saved logins."))
        kept, self.creds = self.creds, handle
        try:
            await super()._sign_in()
        finally:
            self.vault.revoke(handle)
            self.creds = kept

    async def _sign_in_at(self, url: str) -> None:
        """This site asks for the sign-in on some pages only, so open one of those."""
        now = await self.driver.snapshot()
        here = self.portal_url if now.login_required else now.url
        home, self.driver.portal_url = self.driver.portal_url, url
        try:
            await self._sign_in()
        finally:
            self.driver.portal_url = home
        await self.driver.goto(here)

    async def _rested(self) -> None:
        self.locked.clear()
        self.empty.clear()
        self.gate.again = None
        self.before = await self._state()
        if not self.touched:
            self.base = self.before

    async def _signed_in(self) -> None:
        self.locked.clear()
        if not self.touched:
            self.before = await self._state()

    async def _look_after(self) -> bool:
        try:
            _, obs = await self._observe()
            fresh = [b for b in obs.text_blocks if b not in self.page_says and not detect(b)]
            self.complaint = next((b[:200] for b in fresh if _COMPLAINT.search(b) and not _THANKS.search(b)), "")
            self.page_says = fresh[:2]
        except SessionLost:
            await self._sign_in()
            return True
        except site.DriverError:
            await self.driver.goto(self.portal_url)
            return True
        return False

    async def _page(self) -> tuple[Observation, Observation]:
        raw, obs = await super()._observe()
        if self.gate.mine:
            obs.prompt_safe_view = self._hide(obs.prompt_safe_view)
        if self._opening_account:  # a sign-in form beside the form for a new account has boxes with the same names
            fields = [e for e in raw.elements if e.form and e.state == "visible"]
            signs_in = {e.form for e in obs.elements if e.form and e.role == "button" and re.match(r"\W*(?:log|sign)[ -]?in\b", e.name, re.I)}
            asks = {f: sum(e.form == f and e.input_type == "password" for e in fields) for f in {e.form for e in fields}}
            signs_in = {f for f in signs_in if asks[f] == 1 and any(n and other != f for other, n in asks.items())}
            for e in obs.elements:
                if e.form in signs_in:
                    e.state = "hidden"
        return raw, obs

    async def _observe(self) -> tuple[Observation, Observation]:
        if self.history and "observe -> ok" in self.history[-1]:
            await asyncio.sleep(1)  # the page may still be filling in
        await self._to_the_end()
        raw, obs = await self._page()
        if self.driver.can_act and self._opening_account and any(e.input_type == "password" and e.state == "visible" for e in raw.elements):
            await self._new_password()
        if await self._let_load(bool(site.entries(obs))):
            raw, obs = await self._page()
        self.gate.learn(obs, self.goal.objective)
        self._note_places(obs)
        self.trail = [u for u in self.trail if u != raw.url.split("#")[0]] + [raw.url.split("#")[0]]
        self.visited.add(raw.url.split("#")[0])
        for e in obs.elements:
            if e.role == "link" and e.state == "visible" and re.match(r"(?:next(?: page)?|older|more results|show more)\b|[›»>]$", e.name.lower().strip()) and self.driver.inside(e.href):
                self.gate.unread.add(e.href.split("#")[0])
        self.gate.unread -= self.visited
        here = raw.url.split("#")[0]
        grows = any(e.role == "button" and e.state == "visible" and _MORE.match(e.name.strip()) for e in obs.elements)
        pressed = bool(self.clicked and _MORE.match(self.clicked[0].name.strip()))
        if grows and not (pressed and self.clicked and self.clicked[1] == obs.evidence_hash()):
            self.gate.unread.add(here + "#more")
        else:
            self.gate.unread.discard(here + "#more")
        if self.clicked and self.clicked[1] == obs.evidence_hash():
            may = self.gate.may_save(self.clicked[0])
            if may:
                self.gate.escalate(self.clicked[0])
            self.history.append("Pressing that changed nothing on the page that I can see. If it only chose an option, go on." + " If it should have saved something, press it again and the user will be asked to allow it" * may)
        self.clicked = None
        if any(t.kind == "read" or t.pick for t in self.goal.tasks):
            url = raw.url.split("#")[0]
            self.read[url] = [e.shown for e in site.entries(obs)]
            self.said[url] = (obs.title, [b for b in obs.text_blocks if len(b) > 14])
            everywhere = Counter(b for _, blocks in self.said.values() for b in set(blocks))
            texts = [f"{title}: {b}" for u, (title, blocks) in self.said.items() if u != url for b in blocks if everywhere[b] == 1 and REDACTED not in b]
            obs = with_earlier(obs, list(dict.fromkeys([*(x for u, found in self.read.items() if u != url for x in found), *(t[:300] for t in texts)])))
        return raw, obs

    async def _to_the_end(self) -> None:
        """Lists that load more while a person scrolls are read whole."""
        try:
            here = (await self.driver.address()).split("#")[0]
            if here in self.scrolled:
                return
            self.scrolled.add(here)
            if await self.driver.load_more():
                self.gate.endless = True
        except DriverError:
            pass  # reading the page comes next and deals with it

    async def _let_load(self, has_list: bool) -> bool:
        """Opens the page again when the user lets it load its content."""
        if not await self._ask_loading(has_list):
            return False
        self.empty.clear()
        await self.driver.goto(await self.driver.address())
        self.scrolled.clear()
        await self._to_the_end()
        self.before = await self._state(patient=True)
        return True

    async def _ask_loading(self, has_list: bool) -> bool:
        """Requests that the page's scripts need to show its content were blocked. The user decides whether they may be sent."""
        held = [u for u in await self.driver.held_back() if u not in self.asked_loading and not NOISE.search(urlsplit(u).path)]
        if not held:
            return False
        plain = [u for u in held if not any(action_class(re.sub(r"\W+|_", " ", p)) for p in urlsplit(u).path.split("/") if p) and (_SEARCHES if has_list else _LOADS).search(urlsplit(u).path)]
        self.asked_loading |= set(plain)
        if any("graphql" in u.lower() for u in held) and not plain and not has_list:
            self.shut = " This site loads its content with requests that I cannot tell apart from changes, so I kept them blocked."
        if not plain:
            return False
        plain = plain[:5]
        what = "Let this site load its content by sending requests to " + ", ".join(f"{urlsplit(u).netloc}{urlsplit(u).path}" for u in plain) + ". This lasts until the run ends"
        key = canonical_hash([self.run_id, "loading", plain])
        yes = await self.confirmer.ask(run_id=self.run_id, step_id="loading", action_hash=key, action_description=what, warnings=["I cannot see what these requests contain. Their names look like reading, not like a change."])
        self._log("loading", "IRREVERSIBLE", "allowed" if yes else "not_sent", policy_decision="confirm", confirmation_status="approved" if yes else "denied", description=what)
        if not yes:
            raise Stop(False, self._uncertain("You did not allow the site to load its content, so I could not read it."))
        await self.driver.allow_loading(plain, key)
        return True

    async def _watch(self) -> None:
        assert self.view is not None
        now = await self._state() if not self.locked else await site.read_state(self.view, self.reader, self._readable(), self.empty)
        what = site.changed(self.before, now)
        self._log("records", "READ_ONLY", "changed" if what else "unchanged", verified=what)
        if what:
            raise Stop(False, self._uncertain(f"Your {what} on this site changed although you had not approved anything, so I stopped. Please check."))
        self.before.pages = {**self.before.pages, **now.pages}

    # -------------------------------------------------------------------- start

    @property
    def _opening_account(self) -> bool:
        return self.gate.task is not None and self.gate.task.kind == "signup"

    def _signed_out(self, raw: Observation) -> bool:
        return not self._opening_account and super()._signed_out(raw)  # a page with a sign-in form is where new accounts are opened

    async def _inside_account(self) -> bool:
        """Does the site itself, in the second tab, offer to sign out?"""
        if self.view is None:
            self.view = await self.driver.verifier_view()
        try:
            await self.view.goto(self.portal_url)
            raw = await self.view.snapshot()
        except site.DriverError:
            return False
        for e in raw.elements:
            url = e.href.split("#")[0]
            if e.href.startswith("http") and _ACCOUNT.match(e.name) and url not in self.accounts and self.driver.inside(url):
                self.accounts.append(url)
        obs = await self.reader.run(raw)
        return any(_NEVER.match(e.name.strip()) for e in obs.elements)

    async def _begin(self) -> None:
        kinds = [t.kind for t in self.goal.tasks]
        if "signup" in kinds and await self._inside_account():
            raise Stop(False, "You are signed in on this site already, so I did not open another account. Sign out first if you want a new one.")
        if "signin" not in kinds:
            return
        if not self.sign_ins and not await self._inside_account():  # reading the cart may have needed the sign-in already
            await self._log_in()
        for t in self.goal.tasks:
            if t.kind == "signin":
                t.done = "you are signed in"
        if all(t.done for t in self.goal.tasks):
            raise Stop(True, "You are signed in. " + ("The site accepted the login and shows its pages for members." if self.sign_ins else "I checked that the site now offers to sign out."))

    async def _log_in(self) -> None:
        """Signs in because the user asked for it."""
        assert self.view is not None
        try:  # a site without a link to its sign-in asks for it at the cart or the orders
            await self.view.goto(self.portal_url)
            self._note_places(await self.reader.run(await self.view.snapshot()))
        except site.DriverError:
            pass
        for url in list(dict.fromkeys([self.portal_url, *self.accounts, *self._readable()]))[:6]:
            try:
                await self.view.goto(url)
                if not (await self.view.snapshot()).login_required:
                    continue
            except site.DriverError:
                continue
            if not self._login_for(url):
                raise Stop(False, 'I have no login for this site. Add it under Settings, Saved logins, or say it in the request, such as: Log in with email "…" and password "…". The password is kept away from the AI model.')
            await self._sign_in_at(url)
            if await self._inside_account():
                return
            raise Stop(False, "I sent your login, but I cannot see that the site signed you in. Please look at the page.")
        raise Stop(False, "I found no sign-in page that I can read on this site. Open it yourself and try again.")

    # -------------------------------------------------------------- new accounts

    async def _new_password(self) -> None:
        """The password comes from the request, or is made here. The model never sees it."""
        if self.new_login is None:
            saved = self.vault.lease(self.portal_url)
            self.vault.revoke(saved)
            if saved:
                raise Stop(False, "A login for this site is saved already. Forget it under Settings, Saved logins, if you want a new account here.")
            given = self.login[1] if self.login else ""
            self.made_password = not given
            self.gate.secret = "the one you gave" if given else "a new one that I made. It is saved under Settings, Saved logins"
            self._password = given or make_password()
            self.new_login = self.vault.lease(self.portal_url, ("", self._password))
        try:
            await self.driver.fill_new_password(self.vault, self.new_login)
        except (site.DriverError, PermissionError):
            pass  # the site will ask for it, and the run says so

    def _keep_login(self, clean: Element, obs: Observation) -> None:
        """Saved before the form is sent, so that a crash cannot lose the password of an account that exists."""
        if self.new_login is None:
            return
        boxes = [e for e in obs.elements if e.role == "textbox" and e.state == "visible" and e.belongs_with(clean) and e.full and e.input_type != "password"]
        for rx in (r"e-?mail", r"user ?-?(?:name|id)|log ?in", r"phone|mobile"):
            if found := next((e.full for e in boxes if re.search(rx, e.name.lower())), ""):
                self.new_user = found
                break
        if not self.new_user and self.login:
            self.new_user = self.login[0]
        if self.new_user:
            self.vault.revoke(self.new_login)
            self.new_login = self.vault.lease(self.portal_url, (self.new_user, self._password))
            self.vault.store(self.portal_url, self.new_user, self._password)
            self.stored = True
            self.on_event({"type": "logins", "logins": self.vault.origins()})

    async def _account_opened(self) -> Result:
        """Proof is a site that lets the new account in: it offers to sign out, or it accepts the new login."""
        if await self._inside_account():
            return Result("done", "the account is open and you are signed in")
        now = await self.driver.snapshot()
        if self.new_login and await self.driver.fill_new_password(self.vault, self.new_login):
            return Result("none", "the site still shows the form for a new account")
        if self.stored:
            self.creds, before = self.new_login, self.creds
            for url in dict.fromkeys([*([now.url] if now.login_required else []), *self.accounts]):
                try:
                    await self.view.goto(url)  # type: ignore[union-attr]
                    if not (await self.view.snapshot()).login_required:  # type: ignore[union-attr]
                        continue
                    await self._sign_in_at(url)
                except (Stop, site.DriverError):
                    break  # one try is enough
                if await self._inside_account():
                    return Result("done", "the account is open, and signing in with it works")
                break
            self.creds = before
        return Result("unknown", "the site has not let the new account in yet. It may want you to confirm your email first")

    def _check_start(self) -> None:
        """Parts such as "add it to my cart" that never say what "it" is cannot be done, only asked about."""
        acts = False
        for t in list(self.goal.tasks):
            named = words(t.phrase) or t.pick or everything(t) or t.kind in ("create", "submit", "edit", "signup", "signin") or (t.kind == "order" and not t.phrase)
            if t.kind != "read" and not named and not acts:
                self.goal.tasks.remove(t)
                self.unclear.append(t)
            acts = acts or t.kind not in ("read", "order")
        if not self.goal.tasks:
            raise Stop(False, self._ask_which())

    def _ask_which(self) -> str:
        return f'Please say which item you mean by "{self.unclear[0].text}", for example by its name. Nothing was changed for that part.'

    def _facts(self) -> list[str]:
        facts = [f"in plain English the request is: {self.meaning}"] if self.meaning else []
        if self.gate.mine:
            facts.append(f"the user lets you use these saved details: {', '.join('{{' + k + '}}' for k in self.gate.mine)}. You see only their names. To fill one in, type its mark as the value, such as {{{{{next(iter(self.gate.mine))}}}}}, with provenance user_request. Fill every field that has a matching detail")
        if self.seen and any(e.shown for e in self.seen[-1].elements):
            facts.append("this page is in another language and its labels are shown in English here. Copy names from CONTROLS as they are shown. Type search words in the language of the site")
        now = self.gate.task
        for n, t in enumerate(self.goal.tasks, 1):
            state = f"DONE, {t.done}" if t.done else "NOW" if t is now or (now is None and t.kind == "read") else "answer this at the end" if t.kind == "read" else "later"
            facts.append(f'part {n} of {len(self.goal.tasks)}, "{t.text}"' + (f", item: {t.phrase}" if t.phrase and t.whole else "") + f": {state}")
        if now is not None and now.pick and len(self.visited) > 1 and not self.gate.unread:
            facts.append("every page of the list that was found has been read, so the prices can be compared and the item can be chosen now")
        if self._opening_account and self.new_login:
            facts.append("the password boxes of the new account are filled in already")
        facts += [f'"{t.text}" does not say which item it means, so leave it. The user will be asked' for t in self.unclear]
        return facts

    def _regroup(self) -> None:
        """"Salt and Pepper Set" is one product, not two, when the site sells one with that name."""
        for t in self.goal.tasks:
            if t.whole and not t.done and any(site.norm(k) in site.norm(t.whole) and re.search(r" and |,", site.norm(k)) for k in self.gate.known):
                twins = [x for x in self.goal.tasks if x.whole == t.whole and x.kind == t.kind and x is not t]
                if not any(x.done for x in twins):
                    t.phrase, t.whole = t.whole, ""
                    for x in twins:
                        self.goal.tasks.remove(x)
                return

    # -------------------------------------------------------------------- steps

    async def _step(self, step: StepProposal, raw: Observation, obs: Observation) -> bool:
        self._regroup()
        value = step.parameters.value
        if value and self.gate.mine and (real := self._reveal(value)) != value:
            step = step.model_copy(update={"parameters": step.parameters.model_copy(update={"value": real}), "provenance": {**step.provenance, "value": "user_request"}})
            value = real
        if step.parameters.action == "type" and value and foreign(raw) and not self.gate._in_request(value):
            await self.interpreter.learn([value])  # the site is searched in its own language
            self.gate.means[value] = self.interpreter.known.get(value, value)
        self.gate.cart = self.before.of("cart")
        going_on = await super()._step(step, raw, obs)
        if self.gate.mine:
            self.history[:] = [self._hide(h) for h in self.history]
        return going_on

    async def _search_now(self, raw: Observation, form: str) -> bool:
        """A form with one box that only asks, such as a search, is sent at once. Models often go elsewhere first and lose what they typed."""
        inside = [e for e in raw.elements if e.form == form and e.state == "visible"]
        fields = [e for e in inside if e.role not in ("button", "link")]
        button = next((e for e in inside if e.role == "button" and e.submits == "get"), None)
        if len(fields) != 1 or fields[0].role != "textbox" or button is None or self.gate.classify("click", button)[0] is not ActionType.READ_ONLY:
            return False
        try:
            return await self.driver.execute_read_only("click", button, None) == "ok"
        except DriverError:
            return False

    async def _read_only(self, step: StepProposal, decision: Decision, raw: Observation, index: int | None, base: dict) -> bool:
        target = self.gate.last
        ok = await super()._read_only(step, decision, raw, index, base)
        if step.parameters.action in ("type", "select") and target is not None and self.history and "without approval, and that was blocked" in self.history[-1]:
            self.gate.escalate(target)
            self.history[-1] = f'{step.step_id}: {_echo(step)} -> this field saves itself as soon as it is filled in, and that was blocked. Do the same step once more, and the user will be asked to allow it'
            return True
        if target is not None and target.form and self.history and self.history[-1].endswith("-> ok") and (step.parameters.action in ("type", "select") or target.role in ("checkbox", "radio")):
            # A search or a filter does nothing yet. Models tend to read the unchanged list as its result.
            send = next((e.name for e in self.seen[-1].elements if e.form == target.form and e.submits == "get" and e.role == "button" and e.state == "visible"), "")
            if send and step.parameters.action == "type" and await self._search_now(raw, target.form):
                self.history[-1] += f', and "{send}" was pressed too. The page shows the result now'
            elif send:
                self.history[-1] += f', but the list is as before until you press the button "{send}"'
        if step.parameters.action == "click" and target is not None and ok:
            self.gate.opened(target.name)
        if step.parameters.action == "click" and target is not None and target.role not in ("link", "textbox"):
            self.buttons.append(target)
            if self.history and "without approval, and that was blocked" in self.history[-1]:
                self.gate.escalate(target)
                self.history[-1] += ". Press it again if it is the right button, and the user will be asked to allow it"
                return True
            if ok and target.role == "button":
                self.clicked = (target, self.seen[-1].evidence_hash())
        return ok

    async def _irreversible(self, step: StepProposal, decision: Decision, target: Element, clean: Element, obs: Observation, state: str, base: dict) -> None:
        if self.driver.can_act:
            if self.gate.task and self.gate.task.kind in ("create", "submit"):  # what is sent often shows up where the form was opened from
                for url in self.trail[-3:]:  # or on this page, whose list may still be empty
                    self.places.setdefault(url, "list")
            fresh = await self._state()
            if what := site.changed(self.before, fresh):
                raise Stop(False, self._uncertain(f"Your {what} on this site changed although you had not approved anything, so I stopped. Please check."))
            self.before = fresh
            if not self.touched:
                self.base = fresh
            now = await self.driver.snapshot()
            if self._signed_out(now) or page_state(now, index_of(now, target)) != state:
                self._log(step.step_id, "READ_ONLY", "page_changed", **base)
                self.history.append(f"{step.step_id}: {_echo(step)} -> not sent, because the page changed or the session had ended. Look again; any form must be filled in again")
                return
            self.gate.cart = fresh.of("cart")
            decision.description = self.gate.describe(step, clean, _fields(obs, clean, whole=True), obs.tables)
        self.old_pages = set(self.visited)
        await super()._irreversible(step, decision, target, clean, obs, state, base)

    def _note_target(self, clean: Element, obs: Observation) -> None:
        task = self.gate.task
        assert task is not None
        self.item = self.gate.item(clean, obs)
        self.price = self.gate.price(self.item, obs)
        self.values = _fields(obs, clean)
        if task.kind == "signup":
            self._keep_login(clean, obs)
        klass = action_class(clean.name)
        self.doing = "cart_add" if klass == "cart_add" or (klass == "edit" and task.kind in ("cart_add", "order")) else task.kind
        self.page_says = list(obs.text_blocks)
        self.open = True

    async def _verify(self) -> Result:
        task = self.gate.task
        assert task is not None
        if self.doing == "signup":
            await asyncio.sleep(1)
            return await self._account_opened()
        self.in_cart = [e.name for e in self.before.of("cart")]
        wanted = task if self.doing != "cart_add" or task.kind in ("cart_add", "order") else task.model_copy(update={"quantity": 1})
        result = Result("none", "")
        for wait in (0, 1.5, 3):
            await asyncio.sleep(wait)  # some sites need a moment to save
            now = await self._state(patient=wait > 0)
            result = site.check(self.doing, wanted, self.item, self.values, self.base, now, self.price)
            self.before = now
            if result.verdict not in ("none", "unknown"):
                break
        if self.doing == "create" and result.verdict in ("none", "unknown") and (title := await self._own_page()):
            return Result("done", f'the new entry has a page of its own now, "{title}", which shows what you gave when I open it again')
        return result

    async def _own_page(self) -> str:
        """The title of the page that a new entry got, when a second tab shows all of its texts at an address that was not there before."""
        url = (await self.driver.address()).split("#")[0]
        asked = site.norm(self.gate.request)
        texts = [v for _, v in self.values if len(v) > 4 and " " in v and site.norm(v) in asked]
        if not texts or url in self.old_pages or urlsplit(url).query or not self.driver.inside(url) or not re.search(r"\d|-", urlsplit(url).path) or self.view is None:
            return ""
        try:
            await self.view.goto(url)
            there = await self.reader.run(await self.view.snapshot())
        except (DriverError, OSError):
            return ""
        if urlsplit(there.url).path != urlsplit(url).path or there.login_required:
            return ""
        fixed = site.norm(" ".join([*there.text_blocks, *(c for t in there.tables for r in t.rows for c in r)]))  # not what only stands in a box
        return (there.title or "without a title")[:80] if all(site.norm(v) in fixed for v in texts) else ""

    async def _outcome(self, step: StepProposal, decision: Decision, clean: Element, obs: Observation, base: dict, problem: str, lost: bool) -> None:
        sid = step.step_id
        task = self.gate.task
        assert task is not None
        self.touched = True
        result = await self._verify()
        verdict = VERDICTS[result.verdict]
        self.open = result.verdict == "unknown"
        self.no_change = result.evidence if result.verdict == "none" else ""
        self.journal.result(self.run_id, sid, verdict.value)
        self._record(self.run_id).unlink(missing_ok=True)
        self._log(
            sid, "IRREVERSIBLE", "WRONG" if result.verdict == "wrong" else verdict.value, policy_decision="confirm", confirmation_status="approved",
            description=decision.description, verified=result.evidence, reasons=[problem] * bool(problem) + [f'the site asked "{q}", which your approval answered' for q in self.driver.asked()], recovered=lost, **base,
        )
        said = f'{sid}: {_echo(step)}'
        if clean.role == "link" and result.verdict in ("none", "unknown") and opens_page(clean, self.driver.firewall):  # asked about only because the model took it for a change
            self.open, self.no_change, self.sent = False, "", any(t.done for t in self.goal.tasks)
            self.gate.release(clean, obs)
            self.history.append(f"{said} -> ok, that opened a page")
            return
        if result.verdict == "unknown" and self.doing == "order" and self._more_steps(clean):
            self.open = False
            self.history.append(f"{said} -> sent. The checkout goes on: fill in this page with what the user gave, then press its button")
            return
        if self.doing in ("submit", "create", "edit", "delete") and result.verdict in ("none", "unknown") and not (lost or problem) and self._next_page(obs):
            self.open, self.no_change, self.pages_on = False, "", self.pages_on + 1
            self.history.append(f"{said} -> sent. It goes on with this page: fill in what the user gave, then press its button. The user is asked again")
            return
        if self.doing == "create" and result.verdict in ("none", "unknown") and not problem and (kept := self._only_here(obs)):
            self.open = False
            raise Stop(False, f'The open page shows "{kept}", but a second look at the site does not. This site does not seem to save it, so it may be gone when you close the page.{self._done_so_far()}')
        if result.verdict == "wrong":
            raise Stop(False, f"The site did not do what you approved: {result.evidence}. I stopped so that you can check it.{self._done_so_far()}")
        emptied = self.doing == "order" and bool(self.in_cart) and self.before.has("cart") and not self.before.of("cart") and not self.before.has("orders")
        gone = result.verdict == "unknown" and self.doing == "delete" and any(re.search(r"\b(?:deleted|removed)\b", b, re.I) and any(site.norm(f) in site.norm(b) for f in [*facts_given(task), self.item] if re.search(r"[^\W\d_]{3}", f)) for b in self.page_says)
        if gone and _THANKS.search("thank you " + " ".join(self.page_says)) or result.verdict == "unknown" and (self.doing == "submit" or emptied) and not (lost or problem) and any(_RECEIVED.search(b) for b in self.page_says) and not self.complaint:
            self.open = False
            gone = f"The cart, which held {', '.join(self.in_cart)}, is empty now. " if emptied else ""
            task.done = f'the site answered "{" ".join(self.page_says)[:200]}" to "{clean.name}". {gone}It keeps no list where I could check that a second time'
            self.touched = False
            self._also_sent(task)
            if self.gate.task is not None:
                self.history.append(f"{said} -> done, the site confirmed it. Go on with the next part")
                return
            if not any(t.kind == "read" for t in self.goal.tasks):
                raise Stop(not self.unclear, f"Sent. T{task.done[1:]}." if len(self.goal.tasks) == 1 else self._done_so_far().strip())
            self.history.append(f"{said} -> done, the site confirmed it. Now answer the question in the request with finish")
            return
        if result.verdict == "unknown":
            self.open = False
            words_ = f' The page now says: "{" ".join(self.page_says)[:200]}"' if self.page_says else ""
            raise Stop(False, f"The action was sent once, but I could not confirm the outcome: {result.evidence}.{words_}{self._done_so_far()} Check the site before trying again.")
        if result.verdict == "partial":
            self.gate.added = site.count(self.before.of("cart"), self.item) - site.count(self.base.of("cart"), self.item)
            self.gate.release(clean, obs)  # adding the rest is a new action, with its own approval
            self.history.append(f"{said} -> done and checked: {result.evidence}. This part needs more")
            return
        self.gate.again = None
        if result.verdict == "done":
            self.gate.acted.append(self.item if self.doing.startswith("cart") or self.doing in ("delete", "tick") else self._new_name())
            if self.doing != task.kind and self.doing == "cart_add":
                self.history.append(f"{said} -> done and checked: {result.evidence}. Now go on to place the order")
                return
            task.done, self.gate.added = result.evidence + (". Its login is saved under Settings, Saved logins, so I can sign in for you" if self.doing == "signup" and self.stored else ""), 0
            self.touched = False
            self._also_sent(task)
            if self.gate.task is not None:
                self.history.append(f"{said} -> done and checked: {result.evidence}. Go on with the next part")
            elif any(t.kind == "read" for t in self.goal.tasks):
                self.history.append(f"{said} -> done and checked: {result.evidence}. All changes are done. Now answer the question in the request with finish")
            else:
                raise Stop(not self.unclear, self._done_so_far().strip() + (f" {self._ask_which()}" if self.unclear else ""))
            return
        again = self.doing in ("create", "edit", "submit", "signup") and any(e.name == clean.name and e.submits == "post" and e.scope == clean.scope for e in self.seen[-1].elements)
        if not (lost or problem) and again and any(v for _, v in self.values):  # the same details are not sent twice, corrected ones may be
            self.history.append(f"{said} -> the site did not accept the form, which is open again ({result.evidence}). Read what the page says is missing or wrong. Correct it with what the user gave and press again, or finish and say what is missing")
        elif lost or problem:
            self.gate.release(clean, obs)
            self.history.append(f"{said} -> it did not take effect ({result.evidence}); start it again")
        elif self.doing in ("cart_add", "cart_update") and _CHOOSE.search(self.complaint) and self.item not in self.told:  # "Please select a size"
            self.told.add(self.item)  # once: after a second try the button counts as sent
            self.gate.release(clean, obs)
            self.history.append(f'{said} -> not done ({result.evidence}). The page says: "{self.complaint}". Do what is missing if the request says how, then press again. Otherwise finish and ask the user')
        else:
            self.gate.stuck.add((clean.role, clean.name, self.item))
            self.gate.again = (self.item, self.seen[-1].url.split("#")[0], {(e.role, e.name, e.scope) for e in obs.elements if e.state == "visible"})
            self.history.append(f"{said} -> sent, but the site's lists show no change yet ({result.evidence}). Do not repeat it. If this page asks for a further step, do that, otherwise finish")

    def _also_sent(self, done: Task) -> None:
        """"Book it and add the information "allergic to penicillin"" is one form, although it reads like two things to do."""
        held = " ".join(site.norm(v) for _, v in self.values)
        for t in self.goal.tasks:
            words_ = [f for f in facts_given(t) if re.search(r"[^\W\d_]", f) and f not in facts_given(done)]
            if not t.done and t.kind == "create" and done.kind == "submit" and words_ and all(site.norm(f) in held for f in words_):
                t.done = f'"{words_[0]}" went with the same form'
        if self.gate.task is not None:
            self.gate.next_part()

    def _next_page(self, before: Observation) -> bool:
        """Did the button lead to another form, such as "Your details" after a date, or "Really delete?" on a page of its own?"""
        now, task = self.seen[-1], self.gate.task
        if task is None or self.pages_on >= 4 or urlsplit(now.url).path == urlsplit(before.url).path or any(_RECEIVED.search(b) for b in self.page_says):
            return False
        said, given = site.norm(" ".join(now.text_blocks)).replace(",", ""), facts_given(task)
        if task.kind == "create" and given and all(site.norm(f).replace(",", "") in said for f in given if re.search(r"[^\W\d_]", f)):
            return False  # the page of the new entry itself, with a box for comments
        old = {(e.role, e.name) for e in before.elements if e.submits != "" or e.role == "button"} if task.kind != "delete" else set()
        fields = lambda o: {e.name for e in o.elements if e.role in ("textbox", "combobox") and e.state == "visible"}  # noqa: E731
        ahead = [e for e in now.elements if e.role == "button" and e.state in ("visible", "disabled") and e.submits == "post" and (e.role, e.name) not in old  # "Finish" may wait for the fields
                
                 and (action_class(e.name) in ALLOWED[task.kind] or self.gate._own_verb(task, action_class(e.name), e.name))]
        if task.kind == "delete":
            return any(action_class(e.name) in ("delete", "commit") for e in ahead)
        return bool(ahead and fields(now) - fields(before))

    def _more_steps(self, pressed: Element) -> bool:
        """Does the page that answered ask for the next part of a checkout? After the last button it says thank you instead."""
        now = self.seen[-1]
        said = f"{now.title} {' '.join(now.text_blocks[:12])}".lower()
        if action_class(pressed.name) == "order" and not re.match(r"\W*(?:proceed|continue|go|check)", pressed.name.lower()) or re.search(r"thank(?:s| you)|order (?:number|no\b|is placed|confirmed|received)|\bplaced\b", said):
            return False
        onward = re.compile(r"\W*(?:continue|next|proceed|review|preview)\b(?! shopping| browsing)", re.I)
        return any(e.state == "visible" and (onward.match(e.name) or e.role == "button" and action_class(e.name) in ("order", "commit", "edit")) for e in now.elements if e.role in ("button", "link"))

    def _only_here(self, before: Observation) -> str:
        """What the user wanted to create, when the open page shows it as a new entry."""
        held = [e.text for e in site.entries(before)]
        for v in sorted((v for _, v in self.values if len(v) > 2), key=len, reverse=True):
            if any(site.norm(v) in e.text and e.text not in held for e in site.entries(self.seen[-1])):
                return v
        return ""

    def _new_name(self) -> str:
        named = next((v for n, v in self.values if re.search(site.NAME_COL, n.lower()) and v), "")
        return named or max((v for _, v in self.values), key=len, default=self.item)

    # ------------------------------------------------------------------- finish

    async def _finish(self, step: StepProposal, obs: Observation) -> None:
        answer = self.sanitizer.mask(self._reveal((step.parameters.answer or "").strip()))[:6000]
        task = self.gate.task
        self.refused_finish += 1
        if task is not None:
            choice = self.item in self.told and not self.open and bool(_CHOOSE.search(self.complaint))
            if self.refused_finish < 2 and not choice:
                for e in filter(self.gate.may_save, self.buttons):
                    self.gate.escalate(e)
                self._log(step.step_id, "READ_ONLY", "finish_refused", policy_decision="deny", evidence_hash=obs.evidence_hash())
                self.history.append(f'{step.step_id}: finish was not accepted, because "{task.text}" is not done: no approved action has changed the site for it. Go on, or finish again if it cannot be done. If what the request names was not found, it may be closed, archived or in another list: clear the filters, include every status, or use the search of the whole site')
                return
            said = answer[:400] if answer and not detect(answer) and (choice or not self.no_change) else ""
            raise Stop(False, self._uncertain(f'I could not do this part: "{task.text}".' + (f" The planner's reason, which is not verified: {said}" if said else "")))
        asked = " ".join(t.text for t in self.goal.tasks if t.kind == "read")
        problem = self._check_answer(answer, asked)
        if problem == _MORE_PAGES and self.turned < 10 and (following := self._following()):
            # The model sees what it takes for the answer and says so again and again. Turning the page needs no model.
            self.turned += 1
            self.refused_finish -= 1
            self._log(step.step_id, "READ_ONLY", "finish_refused", policy_decision="deny", evidence_hash=obs.evidence_hash(), verified=problem)
            self.history.append(f"{step.step_id}: finish was not accepted yet, because the list has more pages. The next page is open now")
            await self.driver.goto(following)
            return
        self._log(step.step_id, "READ_ONLY", "INDETERMINATE" if problem else "APPLIED", evidence_hash=obs.evidence_hash(), verified=problem or "every line of the answer was matched to one entry on the site")
        if not problem:
            answer = self.answer = self.unheaded or answer
            if self.unshown:
                raise Stop(False, answer + self._earlier_done() + f'\n\nThis may not answer your question: nothing on these lines says "{self.unshown}".')
            raise Stop(not self.unclear, answer + ("\nThe list on this site went on, so this may not be all of it." if self.gate.endless else "") + ("\n" + self._done_so_far().strip() if self._done_so_far() else "") + (f"\n{self._ask_which()}" if self.unclear else ""))
        if self.unmatched and self.refused_finish >= 2 and not self.gate.unread and (_JUDGE.search(asked) or _YES_NO.match(asked)) and not _CANNOT.search(answer) and not detect(answer):
            # A reason or a comparison is nowhere on the page word for word. It is given as what it is.
            self.answer = answer
            own = "all of the above" if len(self.unmatched) > 2 or " ".join(self.unmatched) == answer else " ".join(self.unmatched)
            raise Stop(not self.unclear, answer + self._earlier_done() + f"\n\nThis is the agent's own conclusion from the pages it read, not a line of the site: {own}")
        if self.refused_finish >= 2 and _CANNOT.search(answer) and not detect(answer) and not self.gate.unread:
            raise Stop(False, self._uncertain(f"I could not find this on the site. What the agent says about it, which is not verified: {answer[:400]}"))
        self.history.append(f"{step.step_id}: finish was not accepted, {problem}")
        if self.refused_finish >= 4:
            raise Stop(False, self._uncertain("I could not find an answer that I can back up with what the site shows."))

    def _following(self) -> str:
        here = [e.href.split("#")[0] for e in self.seen[-1].elements if e.role == "link" and e.state == "visible"]
        pages = [u for u in self.gate.unread if not u.endswith("#more")]
        return next((u for u in here if u in pages), min(pages, default=""))

    def entries(self) -> list[str]:
        said = site.norm(self.answer)
        return [e.name for e in sorted(self.gate.known.values(), key=lambda e: said.find(site.norm(e.name))) if site.norm(e.name) in said]

    def _read_on(self) -> list[list[str]]:
        return [list(x) for x in dict.fromkeys(map(tuple, self.backed))][:12] if self.answer else []

    def _earlier_done(self) -> str:
        return "\n" + self._done_so_far().strip() if self._done_so_far() else ""

    def _nothing_found(self) -> bool:
        """Is the open page the empty result of a search or an empty list?"""
        now = self.seen[-1]
        return not site.entries(now) and (bool(urlsplit(now.url).query) or any(_EMPTY.search(b) for b in now.text_blocks))

    def _list(self) -> list[list[str]]:
        said = site.norm(self.answer)
        found = [e for e in self.gate.known.values() if site.norm(e.name) in said]
        if len(found) < 2:
            return []
        columns = list(dict.fromkeys(h for e in found for h, c in e.cells.items() if h and c and h != "details" and not action_class(c)))
        if any(not e.cells or "details" in e.cells for e in found) or not columns:  # cards have no columns of their own
            rows = [[e.name, "" if e.price is None else f"{e.price:g}", "" if e.stock is None else str(e.stock), e.shown] for e in found]
            return [["Name", "Price", "In stock", "Details"], *rows]
        return [[c.capitalize() for c in columns], *([e.cells.get(c, "") for c in columns] for e in found)]

    def _check_answer(self, answer: str, asked: str) -> str:
        """"" when each line can be matched to one entry or line of the site, else what is wrong."""
        self.unmatched, self.backed, self.unheaded = [], [], ""
        if not answer:
            return "no answer was given"
        if detect(answer):
            return "the answer repeats an instruction from a page"
        if self.gate.unread and re.search(r"\b(?:list|all|every|cheapest|lowest|dearest|most expensive|highest|how many|compare|best|better|recommend|suggest)\b", asked.lower()):
            return _MORE_PAGES
        sources = []  # each entry or line, with the title of the page that it is on
        for obs in self.seen:
            lines = [f"{t.title} {len(t.rows)} items products entries" for t in obs.tables] + obs.text_blocks
            lines += [" ".join([t.title, *t.headers, *row]) for t in obs.tables for row in t.rows]
            lines += [f"{e.name} {e.item} {e.scope}" for e in obs.elements if e.role == "link" and e.state == "visible"]  # a version or a price may be a link
            lines += [f"{e.name}: {e.value} {e.scope} {obs.title}" for e in obs.elements if e.role in ("combobox", "textbox") and e.state != "hidden" and e.value]  # "Assigned to: ravi" may stand in a box
            for e in obs.elements:
                if e.role == "combobox" and e.state != "hidden" and 0 < len(e.options) <= 40:  # "Offered by: Arjun Shah, Lata Nair"
                    lines.append(f"{e.name}: {', '.join(e.options)} {obs.title}")
            times = [e.name for e in obs.elements if e.role == "button" and e.state == "visible" and _TIME.fullmatch(e.name.strip())]
            if len(times) > 1:  # the free times of a calendar, with the day that they are for
                days = [b for b in obs.text_blocks if len(b) < 40 and domain.find_dates(b)]
                lines.append(f"{obs.title} {' '.join(days)} free times available: {', '.join(times)}")
            sources += [(site.norm(s).replace(",", ""), site.norm(obs.title), obs.url.split("#")[0], obs.title, s) for s in lines]
        # Words of the question such as "newest version" describe what is asked for. They need not stand beside the figure.
        asking = {w for w in re.findall(r"[^\W\d_]{4,}", site.norm(asked)) if _ASKING.fullmatch(w)}
        subject = [w for w in words(asked) if len(w) > 2 and not _ASKING.fullmatch(w)]
        bad, headings = "", []
        for line in re.split(r"\n|(?<=[a-z)\"][.!?;])\s+", answer):
            line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line)
            plain = site.norm(line).replace(",", "")
            facts = _facts(plain)
            named = [w for w in re.findall(r"[^\W\d_]{4,}", plain) if w not in _COMMON and w not in asking]
            short = bool(facts) and not named  # "Red Mug 219": with so few letters to go by, every word counts
            if short:
                named = [w for w in words(line) if len(w) > 1 and w.isalpha() and w not in asking and not _ASKING.fullmatch(w)] or [w for w in subject if any(w in s or w in title for s, title, *_ in sources)][:1] or subject[:1]
            if not facts and (not named or line.rstrip().endswith(":")):
                continue
            need = len(named) if short else round(len(named) * 0.6)
            behind = [x for x in sources if all(re.search(f, x[0]) for f in facts) and sum(w in x[0] or (bool(facts) and w in x[1]) for w in named) >= need]
            ok = bool(behind)
            if not ok and len(facts) > 1:  # "The lake loop (9 km) is longer than the old mill walk (6 km)" speaks of two entries
                clauses = [c for c in re.split(r"[,;]|\b(?:than|and|while|but|whereas|versus|vs)\b", plain) if _facts(c)]
                each = [self._behind(c, sources, asking) for c in clauses]
                if len(clauses) > 1 and all(each):
                    behind, ok = [], True
                    self.backed += [[x[2], x[3], " ".join(x[4].split())[:160]] for x in each]
            if behind:  # the shortest line that says it, on the page read last
                best = min(reversed(behind), key=lambda x: len(x[4]))
                self.backed.append([best[2], best[3], " ".join(best[4].split())[:160]])
            if not ok and _NOTHING.match(line) and self._nothing_found():
                if self.refused_finish < 2 and any(': type ' in h for h in self.history):
                    return "nothing was found with these words. Try one word in its singular form, or open the list of everything, and then answer"
                continue
            if not ok and line.rstrip().endswith(":") and answer.count("\n") >= 1:
                headings.append(line)  # "Products in Home (3):" is the model's own heading, so it is left out of the answer
                continue
            if not ok:
                self.unmatched.append(line)
                bad = bad or f'this line could not be matched to one entry on the site: "{line[:80]}". Copy the name and figures of one entry per line'
        if bad or (headings and not self.backed):
            return bad or "the answer has a heading and no entry"
        self.unheaded = "\n".join(x for x in answer.split("\n") if not any(h in x for h in headings)).strip()
        if _YES_NO.match(asked) and "yes or no" not in self.told and not re.search(r"\b(?:yes|no|not|none|\w+n't|un\w+able|free|taken|full|out of)\b", answer.lower()):
            self.told.add("yes or no")
            return "this does not answer the question. Look at the page that settles it, then start the answer with yes or no"
        if missing := self._not_shown(answer, asked):
            return missing
        if "state" not in self.told and (more := self._state_link(asked)):
            self.told.add("state")
            return f'nothing on these lines says that they are what the question asks for, and the page has "{more}", which was not opened. Open it, and answer from there'
        if _WROTE.search(asked) and "own page" not in self.told and (more := self._own_page_unread()):
            self.told.add("own page")
            return f'a list shows only a part of each entry. Open the page of "{more}", where comments and details stand, and answer from there'
        # "List the products" without any condition means all of them.
        plain_list = re.match(r"\W*(?:please )?(?:list|show|give me)\b", asked.lower()) and not re.search(r"\b(?:under|below|above|over|with|that|which|only|cheapest|first|top|less|more)\b", asked.lower())
        about = set(words(asked)) & {w for k in self.gate.known for w in words(k)}
        if plain_list and not about and self.refused_finish < 3:
            whole = site.norm(answer)
            left = [k for k in self.gate.known if site.norm(k) not in whole]
            if left and len(left) < len(self.gate.known):
                return f"the answer leaves out {len(left)} entries that were read on this or another page"
        return self._check_newest(answer, asked) or self._check_pick(answer, asked)

    @staticmethod
    def _behind(clause: str, sources: list, asking: set[str]) -> tuple | None:
        """The line that holds all figures of a clause and most of its names. At least one name has to be there."""
        named = [w for w in re.findall(r"[^\W\d_]{4,}", clause) if w not in _COMMON and w not in asking]
        fits = [x for x in sources if all(re.search(f, x[0]) for f in _facts(clause)) and named and sum(w in x[0] or w in x[1] for w in named) >= max(1, round(len(named) * 0.6))]
        return min(reversed(fits), key=lambda x: len(x[4]), default=None)

    def _state_link(self, asked: str) -> str:
        """A link such as "View completed tasks" beside the lines of the answer, when the question asks for the completed ones."""
        states = set(_STATE.findall(asked.lower()))
        said = set(re.findall(r"\w+", site.norm(" ".join(f"{unquote(u)} {t} {line}" for u, t, line in self.backed))))
        if not states or states & said:
            return ""
        on = {u for u, *_ in self.backed}
        return next((e.name for o in self.seen if o.url.split("#")[0] in on for e in o.elements if e.role in ("link", "tab") and e.state == "visible" and states & set(re.findall(r"\w+", e.name.lower())) and e.href.split("#")[0] not in self.visited), "")

    def _own_page_unread(self) -> str:
        """The entry that the answer rests on, when the list links to a page of its own that was not opened."""
        lines = {line for _, _, line in self.backed}
        for o in self.seen:
            for e in o.elements:
                if e.role == "link" and e.state == "visible" and e.href.startswith("http") and e.href.split("#")[0] not in self.visited and self.driver.inside(e.href) and opens_page(e, self.driver.firewall) \
                        and any(site.norm(e.name) in site.norm(x) for x in lines) and len(words(e.name)) > 1:
                    return e.name
        return ""

    def _not_shown(self, answer: str, asked: str) -> str:
        """A name in the question, such as "in the Building queue", that nothing behind the answer mentions. Said once: the page may use another word."""
        self.unshown = ""
        if not self.backed:
            return ""
        behind = site.norm(" ".join(f"{unquote(url)} {title} {line}" for url, title, line in self.backed))
        pages = {url for url, *_ in self.backed if urlsplit(url).query}  # an applied filter stands in the address, one that is only ticked does not
        behind += " " + site.norm(" ".join(f"{e.name} {e.value}" for o in self.seen if o.url.split("#")[0] in pages for e in o.elements if e.value == "checked" or (e.role == "combobox" and e.value)))
        if pages and not (self.history and "the list is as before" in self.history[-1]):  # the panel with the filter may be closed again
            behind += " " + site.norm(" ".join(h for h in self.history if re.search(r": (?:click (?:checkbox|radio|option|link)|select|type) ", h) and " -> ok" in h))
        host = (urlsplit(self.portal_url).hostname or "").lower()
        for name in re.findall(r"(?<=[^\W\d_][ ,])(?:[A-Z][^\W\d_]{2,})(?:[ -][A-Z][^\W\d_]+)*", self.gate.request):
            if name not in asked:
                continue
            if site.norm(name) not in behind and not any(w in behind or w in host for w in site.norm(name).split()):
                self.unshown = name
                if "not shown" in self.told:
                    return ""
                self.told.add("not shown")
                return f'nothing on the lines you used says "{name}". Make sure that the answer is about {name}: use a filter, a column or the entry\'s own page that shows it, and answer again'
        return ""

    def _check_newest(self, answer: str, asked: str) -> str:
        """Lists sorted by letters put 2.20 before 2.3, and models fall for it. Said once: "newest with long support" may rightly be a lower one."""
        if self.said_newer or not re.search(r"\b(?:newest|latest|most recent)\b", asked.lower()):
            return ""
        said: dict[str, tuple] = {}  # the name around the version, such as "commons-io-#-src.zip": the highest one in the answer
        seen: dict[str, tuple] = {}
        for text in [f"{e.name} {e.item}" for o in self.seen for e in o.elements] + [t for o in self.seen for t in o.text_blocks]:
            for name in _VERSIONED.findall(text):
                number = _VERSION.search(name)[0]
                around = name.replace(number, "#", 1).lower()
                value = (tuple(int(n) for n in number.split(".")), name)
                if len(re.findall(r"[^\W\d_]", around)) < 3:
                    continue
                seen[around] = max(seen.get(around, value), value)
                if re.search(rf"(?<![\w.]){re.escape(number)}(?!\.?\d)|{re.escape(name)}", answer):
                    said[around] = max(said.get(around, value), value)
        newer = next((seen[k][1] for k, v in said.items() if seen[k][0] > v[0]), "")
        self.said_newer = bool(newer)
        return newer and f'"{newer}" is also on the page and has a higher version number. Answer with that one, unless the request asks for a special kind that it is not'

    def _check_pick(self, answer: str, asked: str) -> str:
        cheap = bool(re.search(r"\b(?:cheapest|lowest|least expensive)\b", asked.lower()))
        if not cheap and not re.search(r"\b(?:most expensive|dearest|costliest|highest[- ]price)", asked.lower()):
            return ""
        about = set(words(asked)) & {w for k in self.gate.comparable() for w in words(k)}
        rivals = [v for k, v in self.gate.comparable().items() if v.price is not None and about <= set(words(k))]
        on_sale = [v for v in rivals if v.stock != 0]
        if on_sale and re.search(r"\b(?:in stock|available|on sale|buy|order|get)\b", asked.lower()):
            rivals = on_sale  # what is sold out is no answer to "the cheapest that is in stock"
        best = (min if cheap else max)(rivals, key=lambda v: v.price or 0, default=None)
        if best and best.stock == 0 and on_sale:  # without such a word, the best of those that can be bought is right too
            rivals = [*(v for v in rivals if v.price == best.price), (min if cheap else max)(on_sale, key=lambda v: v.price or 0)]
            if any(site.norm(v.name) in site.norm(answer) for v in rivals):
                return ""
        given = lambda name: re.sub(r"[\s.…]+$", "", site.norm(name)) in site.norm(answer)  # noqa: E731  # a tile may show only the start of a long title
        if best is None or given(best.name) or any(v.price == best.price and given(v.name) for v in rivals):
            return ""
        if self.gate.first and best.name not in self.gate.first:
            if f"pick {best.name}" in self.told:
                return ""  # said once: the model has looked at it again and says that it is another kind of thing
            self.told.add(f"pick {best.name}")
        return f"{best.name} at {best.price:g} is {'cheaper' if cheap else 'more expensive'}"

    # ----------------------------------------------------------- after a crash

    def _save_pending(self, step_id: str) -> None:
        path = self._record(self.run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        task = self.gate.task
        assert task is not None
        path.write_text(json.dumps({
            "run_id": self.run_id, "step_id": step_id, "request": self.request, "meaning": self.meaning, "url": self.portal_url, "course": "", "before": [],
            "site": {"task": self.goal.tasks.index(task), "doing": self.doing, "item": self.item, "values": self.values, "price": self.price, "places": self.places, "base": self.base.dump()},
        }), "utf-8")

    async def _recheck(self, record: dict) -> None:
        self.on_event({"type": "started", "run_id": self.run_id, "request": self.request, "meaning": self.meaning, "goal": self.goal.model_dump(), "driver": self.driver.label()})
        saved = record["site"]
        task = self.goal.tasks[saved["task"]]
        for t in self.goal.tasks[: saved["task"]]:
            t.done = t.done or "earlier part"
        self.doing, self.item, self.price, self.places = saved["doing"], saved["item"], saved["price"], saved["places"]
        self.values, self.base = [tuple(v) for v in saved["values"]], State.load(saved["base"])
        now = await self._state()
        result = site.check(self.doing, task, self.item, self.values, self.base, now, self.price)
        verdict = VERDICTS[result.verdict]
        self.journal.result(record["run_id"], record["step_id"], verdict.value)
        self._record(record["run_id"]).unlink(missing_ok=True)
        self._log("recheck", "READ_ONLY", verdict.value, verified=result.evidence)
        if result.verdict in ("done", "partial"):
            raise Stop(True, f"The earlier action did go through. I checked on the site: {result.evidence}.")
        if result.verdict == "none":
            raise Stop(False, f"The earlier action did not take effect: {result.evidence}. Start the task again if you still want it.")
        raise Stop(False, f"The earlier action was sent, and this is what I can see: {result.evidence}. Please check the site.")


def index_of(obs: Observation, e: Element) -> int | None:
    return next((i for i, x in enumerate(obs.elements) if (x.role, x.name, x.scope, x.state) == (e.role, e.name, e.scope, e.state)), None)


def _allowed_details(saved: dict[str, str], request: str, goal: Goal) -> dict[str, str]:
    """Saved details are used only when the request speaks of them: "my details", "my address", or an account without any."""
    low = request.lower()
    if re.search(r"\bmy (?:\w+ )?(?:details?|info(?:rmation)?|data|profile)\b", low) or any(t.kind == "signup" and not facts_given(t) and not re.search(r"\bname\b", t.text.lower()) for t in goal.tasks):
        return saved
    return {k: v for k, v in saved.items() if re.search(rf"\bmy (?:\w+ )?{re.escape(k.lower())}\b", low) or any(re.search(rf"\bmy (?:\w+ )?{re.escape(w)}\b", low) for w in tokens(k) if len(w) > 3)}


def _site_words(text: str) -> str:
    """The shared parts of a run speak of a portal."""
    return re.sub(r"\bportal\b", "site", text)
