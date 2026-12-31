"""Shared data types. Everything that crosses a trust boundary is one of these."""

from __future__ import annotations

import hashlib
import json
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ActionType(str, Enum):
    READ_ONLY = "READ_ONLY"
    IRREVERSIBLE = "IRREVERSIBLE"


class Verdict(str, Enum):
    APPLIED = "APPLIED"
    NOT_APPLIED = "NOT_APPLIED"
    INDETERMINATE = "INDETERMINATE"


class Element(BaseModel):
    role: str
    name: str = ""
    scope: str = ""  # text of the nearest row, card, section or form
    item: str = ""  # heading of the card or page the control belongs to; empty inside table rows
    state: Literal["visible", "hidden", "disabled"] = "visible"
    value: str | None = None  # always None for password fields
    kept: str = Field(default="", exclude=True, repr=False)  # the value before private details were taken out; for the gate and the user, never for the model
    shown: str = Field(default="", exclude=True, repr=False)  # what the page really calls it, when `name` is a translation
    options: list[str] = Field(default_factory=list)
    href: str = ""
    input_type: str = ""
    submits: str = ""  # "", "get" or "post": the method of the form this control submits
    attachment: bool = False
    enter: bool = False  # set by the executor: press Enter in this field instead of clicking it
    fill: str | None = None  # set by the executor: an approved value for a field that saves itself
    opens: str = ""  # names of the controls in the closed tab or menu that this control opens
    form: str = ""  # opaque per-snapshot form number, only used to group fields

    @property
    def full(self) -> str:
        return self.kept or self.value or ""

    def belongs_with(self, control: "Element") -> bool:
        """Is this a field that the control sends? Pages without a form are grouped by card or heading."""
        return self.form == control.form if self.form or control.form else bool(control.item) and self.item == control.item


class Table(BaseModel):
    title: str = ""
    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)

    def records(self) -> list[dict[str, str]]:
        return [dict(zip(self.headers, row)) for row in self.rows]


class Attachment(BaseModel):
    name: str
    text: str
    tag: str = "UNTRUSTED_ATTACHMENT"
    error: str = ""


class Observation(BaseModel):
    """What a driver extracted. Raw until the sanitizer returns a new one."""

    url: str
    origin: str = ""
    title: str = ""
    status: int = 0
    elements: list[Element] = Field(default_factory=list)
    text_blocks: list[str] = Field(default_factory=list)
    tables: list[Table] = Field(default_factory=list)
    hidden_content: list[str] = Field(default_factory=list)
    attachments: list[Attachment] = Field(default_factory=list)
    login_required: bool = False
    lang: str = ""  # what the page says its language is
    untranslated: bool = False  # it is not in English, and its wording could not be translated

    # Filled in by the sanitizer.
    sanitized: bool = False
    injection_flags: list[str] = Field(default_factory=list)
    risk_score: float = 0.0
    quarantined: bool = False
    prompt_safe_view: str = ""

    def evidence_hash(self) -> str:
        return hashlib.sha256(self.prompt_safe_view.encode()).hexdigest()


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TargetSemantic(Strict):
    role: str
    name: str
    within: str = ""


class StepParameters(Strict):
    action: Literal["observe", "click", "type", "select", "enter", "finish"]
    value: str | None = None  # text for `type`, option label for `select`
    answer: str | None = None  # for `finish`


Source = Literal["user_request", "trusted_readonly_observation", "untrusted"]


class StepProposal(Strict):
    step_id: str
    action_type_hint: Literal["READ_ONLY", "IRREVERSIBLE"] = "READ_ONLY"
    target_semantic: TargetSemantic | None = None
    parameters: StepParameters
    expected_effect: str = ""
    provenance: dict[str, Source] = Field(default_factory=dict)


class Decision(BaseModel):
    allowed: bool
    action_type: ActionType = ActionType.READ_ONLY
    action_class: str = ""
    needs_confirmation: bool = False
    reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    checks: list[str] = Field(default_factory=list)  # what code compared with the user's words, for the approval card
    expects: str = ""  # what should be different afterwards, and where that is looked up; empty when it is not known
    action_hash: str = ""
    description: str = ""


class Task(BaseModel):
    """One part of a request for a general website, such as "add two blue mugs to my cart"."""

    kind: Literal["read", "cart_add", "cart_remove", "cart_update", "create", "edit", "tick", "delete", "order", "submit", "signup", "signin"]
    text: str  # the user's own words for this part
    known: bool = True  # do the words say what kind of task it is?
    phrase: str = ""  # the words that name the item
    whole: str = ""  # the phrase before "A and B" was split into two parts
    quantity: int | None = None
    limit: float | None = None  # highest price allowed
    pick: Literal["", "cheapest", "dearest"] = ""
    done: str = ""  # what the site's records showed once this part was finished


class Goal(BaseModel):
    """Built only from the student's own request, never from page content."""

    kind: Literal["register", "drop", "pay", "leave", "transfer", "download", "lookup", "site"]
    objective: str
    course: str = ""
    avoid_clash: bool = False
    dates: list[str] = Field(default_factory=list)  # ISO dates, in request order
    postconditions: list[str] = Field(default_factory=list)
    preconditions: list[str] = Field(default_factory=list)
    max_steps: int = 25
    tasks: list[Task] = Field(default_factory=list)  # only for kind "site"
    today: str = ""  # the portal's own date, when it runs on another one


class Verification(BaseModel):
    verdict: Verdict
    evidence: str = ""


def canonical_hash(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()
