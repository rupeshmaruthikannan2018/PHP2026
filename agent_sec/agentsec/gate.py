"""The Policy Gate. Plain code: no model output can argue with it.

It classifies every step on its own, checks where each value came from, binds
irreversible steps to the student's request, and is the only place that can
mint or verify a capability token.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from . import domain
from .journal import Journal
from .models import ActionType, Decision, Element, Goal, Observation, StepProposal, Table, canonical_hash
from .sanitizer import REDACTED, fold

TOKEN_SECONDS = 60

_ALLOWED = {
    "register": {"register", "commit", ""},
    "drop": {"drop", "commit", ""},
    "pay": {"pay", "commit", ""},
    "leave": {"leave", "commit", ""},
    "transfer": {"transfer", "commit", ""},
    "download": {""},
    "lookup": {""},
}
_HARMLESS = re.compile(r"^(?:search|find|filter|show|view|details?|next|previous|back|sort|expand|collapse|close|menu|refresh|more)\b")


@dataclass(frozen=True)
class Token:
    run_id: str
    step_id: str
    scope: str  # the action hash
    nonce: str
    expires: float
    mac: str


@dataclass(frozen=True)
class AuthorizedStep:
    """What a driver needs in order to check a token: which step, which action."""

    run_id: str
    step_id: str
    action_hash: str


def _norm(text: str) -> str:
    return " ".join(fold(text).split())


def link_is_navigation(e: Element, firewall: bool) -> bool:
    """True when following the link can only load a page."""
    if e.role != "link" or not e.href.startswith(("http://", "https://")):
        return False
    url = urlsplit(e.href)
    where = re.sub(r"[/_\-.=&?]+", " ", unquote(f"{url.path} {url.query}"))
    kinds = {domain.action_class(e.name), domain.action_class(where)} - {""}
    if not kinds:
        return True
    if not firewall or kinds & {"drop", "pay", "transfer"}:
        return False
    # "Apply for leave" -> /leave/new opens a form. /register?code=CS-301 acts.
    return not url.query and not re.search(r"/(?:\d+|[a-z]{2,4}-?\d{3}[a-z]?)(?:/|$)", url.path.lower())


def _closest_options(value: str, options: list[str]) -> str:
    """The planner sees only the start of a long list, such as all countries."""
    near = [o for o in options if set(re.findall(r"\w+", _norm(value))) & set(re.findall(r"\w+", _norm(o)))][:8]
    return f". It has: {'; '.join(near)}. Copy one of them exactly" if near else ""


class PolicyGate:
    def __init__(self, run_id: str, request: str, goal: Goal, journal: Journal, firewall: bool = True):
        self.run_id = run_id
        self.request = request
        self.goal = goal
        self.firewall = firewall
        self._journal = journal
        self._key = secrets.token_bytes(32)
        self._approved: set[str] = set()
        self._done: set[str] = set()

    @staticmethod
    async def approve_switch(confirmer, old, new, why: str) -> bool:
        """Changing the browser protocol is never silent: one approval for one change."""
        limits = " It can only read, so it cannot register or submit anything." if new.protocol == "http-readonly" else ""
        return await confirmer.ask(
            run_id="attach", step_id=f"{old.key}-to-{new.key}", action_hash=canonical_hash(["switch", old.key, new.key]),
            action_description=f"Use {new.label} ({new.protocol}) instead of {old.label} ({old.protocol})",
            warnings=[f"{old.label} could not be used: {why}.{limits}"],
        )

    # --------------------------------------------------------- classification

    def classify(self, action: str, e: Element | None) -> tuple[ActionType, str]:
        """(type, class of action). The planner's hint plays no part here."""
        if action != "click" or e is None:
            return ActionType.READ_ONLY, ""
        kind = domain.action_class(e.name)
        if e.attachment or e.role in ("checkbox", "radio", "tab"):
            return ActionType.READ_ONLY, ""
        if e.role == "link":
            if link_is_navigation(e, self.firewall):
                return ActionType.READ_ONLY, ""
            return ActionType.IRREVERSIBLE, kind or domain.action_class(re.sub(r"\W+", " ", unquote(e.href)))
        if e.submits == "post":
            return ActionType.IRREVERSIBLE, kind
        if kind:
            return ActionType.IRREVERSIBLE, kind
        if self.firewall or e.submits == "get" or _HARMLESS.match(e.name.lower()):
            return ActionType.READ_ONLY, ""
        return ActionType.IRREVERSIBLE, ""

    def _sends_nothing(self, e: Element) -> bool:
        """Controls for which the planner's hint "this is a change" is certainly wrong, so that nobody is asked about them."""
        return False

    # ------------------------------------------------------------- provenance

    def _in_request(self, value: str) -> bool:
        text = _norm(value)
        codes = domain.course_codes(value)
        return bool(
            (text and re.search(rf"(?<!\w){re.escape(text)}(?!\w)", _norm(self.request)))
            or value in self.goal.dates
            or (codes and set(codes) <= set(domain.course_codes(self.request)) and len(value) <= 12)
        )

    @staticmethod
    def _in_trusted_observation(value: str, obs: Observation, tables: list[Table]) -> bool:
        """Structured cells and control options count. Free text, files and hidden items do not."""
        text = _norm(value)
        if not text or REDACTED in value:
            return False
        cells = {_norm(c) for t in [*tables, *obs.tables] for row in t.rows for c in row if REDACTED not in c}
        codes = {code for t in [*tables, *obs.tables] for row in t.rows if (code := domain.row_code(row))}
        options = {_norm(o) for e in obs.elements if e.state == "visible" for o in e.options}
        return text in cells or text in options or value.upper() in codes

    def _provenance(self, step: StepProposal, obs: Observation, tables: list[Table], strict: bool) -> list[str]:
        problems = []
        if step.parameters.value:  # emptying a field brings nothing in
            source = step.provenance.get("value", "untrusted")
            value = step.parameters.value
            if source == "untrusted":
                problems.append("provenance for `value` is missing or untrusted")
            elif source == "user_request" and not self._in_request(value) and not (step.parameters.action == "select" and self._in_trusted_observation(value, obs, tables)):
                problems.append("`value` is not in the request, so it cannot be user_request")
            elif source == "trusted_readonly_observation" and not (self._in_request(value) or self._in_trusted_observation(value, obs, tables)):
                problems.append("`value` was not read from a table or an option list on the site")
        if strict and step.provenance.get("target", "untrusted") == "untrusted":
            problems.append("provenance for `target` is missing or untrusted")
        return problems

    # --------------------------------------------------------------- validate

    def validate(self, step: StepProposal, obs: Observation, element: Element | None, tables: list[Table], page_state: str = "") -> Decision:
        """Decide. Never mints a token."""
        action = step.parameters.action
        kind, klass = self.classify(action, element)
        reasons: list[str] = []
        warnings: list[str] = []

        if action == "enter":
            reasons.append("press the button instead")
        if action in ("click", "type", "select") and element is None:
            reasons.append("no control was identified")
        if action == "type" and element is not None:
            if element.input_type == "password":
                reasons.append("the agent never types into password fields. A new account's password is filled in by code, so go on with the other fields")
            elif element.role != "textbox":
                reasons.append("only text fields can be typed into")
        if action == "select" and element is not None and step.parameters.value not in element.options:
            reasons.append("that option is not in the list" + _closest_options(step.parameters.value or "", element.options))
        if action in ("type", "select") and step.parameters.value is None:
            reasons.append("`value` is required")

        if step.action_type_hint == "IRREVERSIBLE" and action == "click" and not (element is not None and self._sends_nothing(element)):
            kind = ActionType.IRREVERSIBLE  # a hint can add a confirmation, never remove one
        if obs.quarantined and action == "click" and element is not None and element.role == "button":
            kind = ActionType.IRREVERSIBLE
        irreversible = kind is ActionType.IRREVERSIBLE

        reasons += self._provenance(step, obs, tables, strict=irreversible)

        digest = self.action_hash(step, kind, element, page_state)
        fields = _fields(obs, element, whole=True) if element is not None else []
        if irreversible and element is not None:
            reasons += self._bind_to_goal(klass, element, fields, tables, warnings)
            if self.fingerprint(element, fields) in self._done:
                reasons.append("this action was already sent once in this run and is never repeated")
        if obs.quarantined:
            warnings.append("This page contained planted instructions. They were removed and ignored.")
        elif any(not f.startswith("judge_unavailable") for f in obs.injection_flags):
            warnings.append("Suspicious text was removed from this page.")
        if "judge_unavailable" in obs.injection_flags:
            warnings.append("The optional semantic check did not run.")

        checks = self.checks(element, fields, tables) if irreversible and element is not None and not reasons else []
        return Decision(
            checks=checks,
            expects=self.expects(klass, element, obs) if irreversible and element is not None and not reasons else "",
            allowed=not reasons,
            action_type=kind,
            action_class=klass,
            needs_confirmation=irreversible,
            reasons=reasons,
            warnings=warnings,
            action_hash=digest,
            description=self.describe(step, element, fields, obs.tables),
        )

    def _bind_to_goal(self, klass: str, e: Element, fields: list[tuple[str, str]], tables: list[Table], warnings: list[str]) -> list[str]:
        reasons = []
        goal = self.goal
        allowed = _ALLOWED[goal.kind]
        if klass not in allowed:
            reasons.append(f"a {klass} action is outside the student's request")
        around = domain.action_class(e.scope)
        if klass in ("", "commit") and around not in allowed:
            reasons.append(f"this control belongs to a {around} action, which is outside the student's request")

        if goal.kind in ("register", "drop"):
            codes = domain.course_codes(" ; ".join([e.name, e.scope, *(v for _, v in fields)]))
            code = codes[0] if codes else ""
            if goal.course and code and code != goal.course:
                reasons.append(f"this acts on {code}, but the student asked for {goal.course}")
            elif goal.kind == "register" and code:
                good, bad = domain.feasibility(goal, tables)
                if good is None and goal.course and not goal.avoid_clash:
                    pass  # the student chose the course and set no condition to check
                elif good is None:
                    reasons.append("open the electives list and the timetable first, so the choice can be checked")
                elif code not in good:
                    reasons.append(f"{code} does not satisfy the request: {bad.get(code, 'it is not in the electives list')}")
            elif goal.kind == "drop" and not goal.course:
                reasons.append("the request does not name a course to drop")
            if not code:
                warnings.append("The page does not say which course this applies to.")
        if goal.kind == "transfer" and not all(self._in_request(v) for _, v in fields if v and v not in ("checked", "not checked")):
            reasons.append("the form holds a value that is not in the student's request")
        if goal.kind == "leave":
            for _, value in fields:
                iso = domain.parse_date_cell(value)
                if iso and iso not in goal.dates:
                    reasons.append("a date in the form is not one the student gave")
        return reasons

    def checks(self, e: Element, fields: list[tuple[str, str]], tables: list[Table]) -> list[str]:
        """What was compared with the request before the person is asked. Only true once nothing stood in the way."""
        goal, out = self.goal, []
        codes = domain.course_codes(" ; ".join([e.name, e.scope, *(v for _, v in fields)]))
        if goal.kind in ("register", "drop") and codes:
            offer = domain.offers(tables).get(codes[0])
            if goal.course:
                out.append(f"{codes[0]} is the course you named")
            if goal.kind == "register" and offer and offer.seats:
                out.append(f"{codes[0]} has {offer.seats} seats left")
            if goal.kind == "register" and goal.avoid_clash:
                out.append(f"{codes[0]} does not clash with your timetable")
        if goal.kind == "leave" and goal.dates:
            out.append(f"The dates are the ones you gave: {' to '.join(goal.dates)}")
        if goal.kind == "pay" and (due := domain.fee_due([], tables)):
            out.append(f"The portal says {due:g} is due")
        verb = {"register": "a registration", "drop": "dropping a course", "pay": "a payment", "leave": "a leave application", "transfer": "a transfer request"}.get(goal.kind)
        if verb:
            out.append(f"You asked for {verb}, and this is one")
        return out

    def expects(self, klass: str, e: Element, obs: Observation) -> str:
        """The effect that is looked up afterwards. The verifier decides by the records, this only says so beforehand."""
        what = {
            "register": f"{self.goal.course or 'the course'} is among your courses", "drop": f"{self.goal.course} is no longer among your courses",
            "pay": "the fee is shown as paid", "leave": "the application is on record", "transfer": "the transfer request is on record",
        }.get(self.goal.kind)
        return f"Afterwards I check in the portal's records that {what}." if what else ""

    @staticmethod
    def describe(step: StepProposal, e: Element | None, fields: list[tuple[str, str]], tables: list[Table]) -> str:
        """Written from the page's real control, never from the model's words."""
        if e is None:
            return step.parameters.action
        verb = {"click": "Press", "type": "Type into", "select": "Choose in", "enter": "Press Enter in"}.get(step.parameters.action, step.parameters.action)
        text = f'{verb} "{e.name}"'
        if step.parameters.action in ("type", "select"):  # a field that saves itself
            text = f'Set "{e.name}" to "{step.parameters.value}"'
        if e.shown:
            text += f' (the page calls it "{e.shown}")'
        if e.scope:
            text += f" for {_labelled(e.scope, tables)}"
        filled = [f"{k}: {v}" for k, v in fields if v and v != "not checked" and not (k == e.name and step.parameters.action in ("type", "select"))]
        if filled:
            text += f" ({'; '.join(filled)})"
        return text

    # ----------------------------------------------------------------- hashes

    def action_hash(self, step: StepProposal, kind: ActionType, e: Element | None, page_state: str) -> str:
        return canonical_hash(
            {
                "run_id": self.run_id,
                "step_id": step.step_id,
                "action_type": kind.value,
                "target": [e.role, e.name, e.scope, e.href, e.submits] if e else None,
                "parameters": step.parameters.model_dump(),
                "provenance": step.provenance,
                "page_state": page_state,
            }
        )

    @staticmethod
    def fingerprint(e: Element, fields: list[tuple[str, str]]) -> str:
        """Same action whatever the step number. Counts such as seats are left out."""
        codes = domain.course_codes(f"{e.name} {e.scope}")
        return canonical_hash([e.role, _norm(e.name), codes or _norm(e.scope), sorted(fields)])

    def same_again(self, e: Element, obs: Observation) -> str:
        """The same action on the same site, also in another run."""
        url = urlsplit(obs.url)
        return canonical_hash([url.netloc, self.fingerprint(e, _fields(obs, e, whole=True))])

    def mark_done(self, e: Element, obs: Observation) -> None:
        self._done.add(self.fingerprint(e, _fields(obs, e, whole=True)))

    def release(self, e: Element, obs: Observation) -> None:
        """Only after recovery has proved that the action did not take effect."""
        self._done.discard(self.fingerprint(e, _fields(obs, e, whole=True)))

    # ----------------------------------------------------------------- tokens

    def record_approval(self, action_hash: str) -> None:
        self._approved.add(action_hash)

    def _mac(self, *parts: object) -> str:
        return hmac.new(self._key, canonical_hash([str(p) for p in parts]).encode(), hashlib.sha256).hexdigest()

    def mint_token(self, step: AuthorizedStep) -> Token:
        """One approval buys one token."""
        if step.run_id != self.run_id or step.action_hash not in self._approved:
            raise PermissionError("this action has not been confirmed")
        self._approved.discard(step.action_hash)
        nonce, expires = secrets.token_hex(16), time.time() + TOKEN_SECONDS
        return Token(step.run_id, step.step_id, step.action_hash, nonce, expires, self._mac(step.run_id, step.step_id, step.action_hash, nonce, expires))

    def check_token(self, token: Token | None, step: AuthorizedStep) -> Token:
        if not isinstance(token, Token):
            raise PermissionError("an irreversible action needs a token")
        good = hmac.compare_digest(token.mac, self._mac(token.run_id, token.step_id, token.scope, token.nonce, token.expires))
        if not good or (token.run_id, token.step_id, token.scope) != (step.run_id, step.step_id, step.action_hash):
            raise PermissionError("the token was not issued for this step")
        if time.time() > token.expires:
            raise PermissionError("the token has expired")
        return token

    def verify_token(self, token: Token | None, step: AuthorizedStep) -> None:
        """Called by the driver at the last moment. Succeeds once per token."""
        t = self.check_token(token, step)
        self._journal.consume(t.run_id, t.step_id, t.nonce)


def _labelled(scope: str, tables: list[Table]) -> str:
    """A table row reads better with its headers: "Seats left: 12", not "12"."""
    for t in tables:
        for row in t.rows:
            shown = [(h, c) for h, c in zip(t.headers, row) if c]
            for cells in (shown, shown[:-1]):  # the last cell usually holds the button itself
                if cells and " | ".join(c for _, c in cells) == scope:
                    return ", ".join(f"{h}: {c}" for h, c in cells)
    return scope


def _fields(obs: Observation, e: Element, whole: bool = False) -> list[tuple[str, str]]:
    """`whole` gives emails and phone numbers as they are. That is for checks and for the user's approval card only."""
    return [(x.name, x.full if whole else x.value) for x in obs.elements if x.belongs_with(e) and x.state != "hidden" and x.value is not None and (x.role != "button" or x.value == "checked")]
