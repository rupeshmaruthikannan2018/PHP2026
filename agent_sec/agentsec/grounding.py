"""Finds the control a proposal names, by role, name and surrounding text."""

from __future__ import annotations

from urllib.parse import urlsplit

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


def _one_address(controls: list[Element]) -> bool:
    """Usable links with one name that all lead to one page."""
    first = controls[0]
    return all(e.role == "link" and e.state == "visible" and e.href and not e.href.endswith("#") and not e.submits and (e.href, _norm(e.name)) == (first.href, _norm(first.name)) for e in controls)


def resolve(obs: Observation, target: TargetSemantic) -> int:
    """Index of the one visible, enabled control that matches, or raises."""
    name, within = _norm(target.name), _norm(target.within)
    if not name:
        raise NotFound("the target has no name")

    def scoped(e: Element) -> bool:
        return not within or within in _norm(e.scope) or (e.role == "link" and target.within.strip().startswith("/") and urlsplit(e.href).path == target.within.strip())

    shown = [(i, e) for i, e in enumerate(obs.elements) if e.state != "hidden" and e.role == target.role and scoped(e)]
    hits = [(i, e) for i, e in shown if _norm(e.name) == name]
    if not hits:
        hits = [(i, e) for i, e in shown if name in _norm(e.name)]
    if not hits and within:
        # A model may copy the text of the whole row, or one that was cut short. One clear match is enough.
        near = set(within.split())
        close = [(i, e) for i, e in enumerate(obs.elements) if e.state != "hidden" and e.role == target.role and _norm(e.name) == name]
        hits = [(i, e) for i, e in close if len(near & set(_norm(f"{e.item} {e.scope} {e.name}").split())) >= 0.7 * len(near)]
        if not hits and close and _one_address([e for _, e in close]):
            hits = close  # it said the place wrongly, but there is only one page to go to
    if not hits:
        if any(e.state == "hidden" and _norm(e.name) == name for e in obs.elements):
            raise NotUsable("that control is hidden from the student")
        raise NotFound(f"no visible {target.role} with that name" + (" in that place" if within else ""))
    if len(hits) > 1 and _one_address([e for _, e in hits]):
        hits = hits[:1]  # the same link twice, such as in the menu and in the page: either one will do
    if len(hits) > 1 and not within and len(bare := [(i, e) for i, e in hits if not e.scope]) == 1:
        hits = bare  # the planner copied a control that stands without a place, such as the button of the search at the top
    if len(hits) > 1:
        paths = [urlsplit(e.href).path for _, e in hits]
        if all(paths) and len(set(paths)) == len(paths) <= 6:
            raise Ambiguous(f"{len(hits)} links have this name and lead to different pages; set `within` to the address of the right one: {', '.join(paths)}")
        places = list(dict.fromkeys(e.scope[:60] for _, e in hits if e.scope))
        near_ = f", such as {'; '.join(places)}" if 1 < len(places) <= 4 else ""
        raise Ambiguous(f"{len(hits)} controls match; set `within` to the text of the right row{near_}")
    index, element = hits[0]
    if element.state == "disabled":
        raise NotUsable("that control is disabled")
    if REDACTED in element.name:
        raise NotUsable("that control's label contained planted instructions")
    same = [e for e in obs.elements if e.state != "hidden" and (e.role, e.name, e.scope) == (element.role, element.name, element.scope) and (e.role != "link" or not e.href or e.href == element.href)]
    if len(same) > 1 and not _one_address(same):
        raise Ambiguous("identical controls cannot be told apart")
    return index
