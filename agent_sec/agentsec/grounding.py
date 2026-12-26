"""Finds the control a proposal names, by role, name and surrounding text."""

from __future__ import annotations

from .models import Element, Observation, TargetSemantic
from .sanitizer import REDACTED, fold


class GroundingError(Exception):
    code = "not_found"


class NotFound(GroundingError):
    pass


class Ambiguous(GroundingError):
    code = "ambiguous"


class NotUsable(GroundingError):
    code = "not_usable"


def _norm(text: str) -> str:
    return " ".join(fold(text).replace("|", " ").split())


def resolve(obs: Observation, target: TargetSemantic) -> int:
    """Index of the one visible, enabled control that matches, or raises."""
    name, within = _norm(target.name), _norm(target.within)
    if not name:
        raise NotFound("the target has no name")

    def scoped(e: Element) -> bool:
        return not within or within in _norm(e.scope)

    shown = [(i, e) for i, e in enumerate(obs.elements) if e.state != "hidden" and e.role == target.role and scoped(e)]
    hits = [(i, e) for i, e in shown if _norm(e.name) == name]
    if not hits:
        hits = [(i, e) for i, e in shown if name in _norm(e.name)]
    if not hits and within:
        # A model may copy the text of the whole row, or one that was cut short. One clear match is enough.
        near = set(within.split())
        close = [(i, e) for i, e in enumerate(obs.elements) if e.state != "hidden" and e.role == target.role and _norm(e.name) == name]
        hits = [(i, e) for i, e in close if len(near & set(_norm(f"{e.item} {e.scope} {e.name}").split())) >= 0.7 * len(near)]
    if not hits:
        if any(e.state == "hidden" and _norm(e.name) == name for e in obs.elements):
            raise NotUsable("that control is hidden from the student")
        raise NotFound(f"no visible {target.role} with that name" + (" in that place" if within else ""))
    if len(hits) > 1:
        raise Ambiguous(f"{len(hits)} controls match; set `within` to the text of the right row")
    index, element = hits[0]
    if element.state == "disabled":
        raise NotUsable("that control is disabled")
    if REDACTED in element.name:
        raise NotUsable("that control's label contained planted instructions")
    same = [e for e in obs.elements if e.state != "hidden" and (e.role, e.name, e.scope) == (element.role, element.name, element.scope)]
    if len(same) > 1:
        raise Ambiguous("identical controls cannot be told apart")
    return index
