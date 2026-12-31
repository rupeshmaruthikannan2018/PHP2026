"""Sends authorised actions to the one driver chosen for the run."""

from __future__ import annotations

import re

from .drivers.base import Driver, DriverError
from .gate import AuthorizedStep, PolicyGate
from .journal import Journal
from .tasks import AMOUNT, MARK
from .models import ActionType, Decision, Element, Observation, StepProposal, canonical_hash


_DUE = re.compile(rf"\b(?:total|amount|due|payable|to pay|balance|fare|price|fee)\b[^\d]{{0,20}}?({AMOUNT})", re.I)
_SUM = re.compile(rf"{MARK}\s?(?:{AMOUNT})|(?:{AMOUNT})\s?{MARK}", re.I)


def terms(obs: Observation) -> tuple[str, list[str]]:
    """What the user agreed to beyond the control and its form: the page it is on, and the sums that this page asks for."""
    lines = [*obs.text_blocks, *(" ".join(r) for t in obs.tables for r in t.rows)]
    named = {m[1] for line in lines for m in _DUE.finditer(line)}
    return obs.url.split("#")[0], sorted(named or {m[0] for line in lines for m in _SUM.finditer(line)})  # without a word for it, as in other languages, every sum counts


class PageChanged(Exception):
    """The control or its form is no longer what was checked or approved."""


def page_state(raw: Observation, index: int | None) -> str:
    """Exact state of a control and its form, taken from the unredacted page."""
    if index is None:
        return ""
    e = raw.elements[index]
    fields = [
        [x.name, x.value]
        for x in raw.elements
        if x.belongs_with(e) and x.state != "hidden" and x.input_type != "password" and x.value is not None
    ]
    return _state(e.role, e.name, e.scope, e.state, e.href, e.submits, fields)


def _state(role: str, name: str, scope: str, state: str, href: str, submits: str, fields: list) -> str:
    return canonical_hash([role, name, scope, state, href, submits, [list(f) for f in fields]])


def _aim(step: StepProposal, target: Element | None) -> Element | None:
    if target is None or step.parameters.action not in ("enter", "type", "select"):
        return target
    return target.model_copy(update={"enter": True} if step.parameters.action == "enter" else {"fill": step.parameters.value})


class Executor:
    def __init__(self, driver: Driver, gate: PolicyGate, journal: Journal):
        self.driver, self.gate, self.journal = driver, gate, journal

    async def read_only(self, step: StepProposal, decision: Decision, target: Element | None) -> str:
        if not decision.allowed or decision.action_type is not ActionType.READ_ONLY:
            raise PermissionError("not an approved read-only step")
        return await self.driver.execute_read_only(step.parameters.action, _aim(step, target), step.parameters.value)

    async def irreversible(self, step: StepProposal, decision: Decision, target: Element, obs: Observation, clean: Element, state: str, agreed: tuple[str, list[str]] | None = None) -> None:
        """Mint, re-check, burn, send once. There is no retry on any path."""
        if not decision.allowed:
            raise PermissionError("the gate refused this step")
        action = AuthorizedStep(self.gate.run_id, step.step_id, decision.action_hash)
        token = self.gate.mint_token(action)
        try:
            if agreed is not None and (found := terms(await self.driver.snapshot())) != agreed:
                raise PageChanged(f"the page showed {', '.join(agreed[1]) or 'no sum'} when you were asked and {', '.join(found[1]) or 'no sum'} afterwards" if found[0] == agreed[0] else "another page was open after the approval")
            now = await self.driver.inspect(target)
        except DriverError as e:
            raise PageChanged(str(e)) from None
        current = _state(now["role"], now["name"], now["scope"], now["state"], now["href"], now["submits"], now["fields"])
        if current != state or self.gate.action_hash(step, decision.action_type, clean, current) != decision.action_hash:
            raise PageChanged("the page changed after the action was approved")
        self.gate.check_token(token, action)
        self.journal.burn(action.run_id, action.step_id, token.nonce, action.action_hash, self.gate.same_again(clean, obs))
        if Journal.settle is not None:
            await Journal.settle()
        self.gate.mark_done(clean, obs)
        await self.driver.execute_irreversible(action, _aim(step, target), token)
