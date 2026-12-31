"""Decide whether the logs could have shown an action at all.

"Not in the logs" only means "unused" when the logs would have shown it. AWS keeps
item-level activity (reading an S3 object, writing a DynamoDB row, ...) out of
CloudTrail unless data events are switched on, and never logs some permissions.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from . import catalog, textfile
from .iam import as_list, covers


@dataclass
class Selector:
    kind: str  # "management" or a data event resource type
    read: bool = True
    write: bool = True
    prefixes: list | None = None  # None = every resource
    excluded: set = field(default_factory=set)  # IAM prefixes left out


@dataclass
class Coverage:
    selectors: list
    source: str = "assumed: management events only (the AWS default)"
    home: str | None = None  # set when the trail records this one region only ("" = its name is not known)
    regions_known: bool = False

    @property
    def assumed(self) -> bool:
        return self.source.startswith("assumed")

    @classmethod
    def default(cls):
        return cls([Selector("management")])

    def sees(self, action: str, resources: tuple) -> tuple[bool, str]:
        """(could the logs show this action on these resource patterns, why not)."""
        kind, rtype = catalog.visibility(action)
        svc = action.split(":")[0]
        if kind == catalog.NEVER:
            return False, "CloudTrail never records this permission"
        if kind == catalog.UNSURE:
            return False, f"it is not confirmed which {svc} calls CloudTrail records"
        sides = _sides(action)
        if kind == catalog.MANAGEMENT:
            if all(any(s.kind == "management" and getattr(s, side) and svc not in s.excluded for s in self.selectors)
                   for side in sides):
                return True, ""
            return False, f"the trail does not record {' and '.join(sides)} management events for {svc}"
        if all(self._shows(rtype, side, resources) for side in sides):
            return True, ""
        return False, f"{rtype} data events are not logged for these resources"

    def _shows(self, rtype: str, side: str, resources: tuple) -> bool:
        prefixes = []
        for s in self.selectors:
            if s.kind == rtype and getattr(s, side):
                if s.prefixes is None:
                    return True
                prefixes += s.prefixes
        return bool(prefixes and resources and all(any(_prefix_covers(p, r) for p in prefixes) for r in resources))


# Calls the IAM catalogue lists as changes although CloudTrail may file them as reads, and the other way round.
_LIKE_A_READ = re.compile(r"Get|List|Describe|Head|BatchGet|Search|Query|Select|Lookup|Check|Test|Validate|Verify|Simulate|"
                          r"Preview|Estimate|Generate|Encrypt|Decrypt|ReEncrypt|Sign|Assume|Invoke|Export|Start\w*Query")
_LIKE_A_WRITE = re.compile(r"Create|Delete|Put|Update|Modify|Start|Stop|Send|Set|Add|Remove|Run|Assume")


def _sides(action: str) -> tuple:
    """Whether CloudTrail files a call under read or write. Its answer is not always that of the IAM catalogue:
    kms:Decrypt and sts:AssumeRole are writes there and reads in the log. When the name leaves room for doubt, a
    trail has to record both before silence means anything."""
    svc, name = action.split(":")
    read = catalog.is_read(action)
    if svc in ("kms", "sts") or (_LIKE_A_WRITE if read else _LIKE_A_READ).match(name):
        return ("read", "write")
    return ("read",) if read else ("write",)


def _prefix_covers(prefix: str, resource: str) -> bool:
    if covers(prefix + "*", resource):
        return True
    return prefix.endswith("/") and resource == prefix[:-1]  # listing the bucket itself


def _basic(sel: dict) -> list[Selector]:
    rw = sel.get("ReadWriteType", "All")
    read, write = rw in ("All", "ReadOnly"), rw in ("All", "WriteOnly")
    out = []
    if sel.get("IncludeManagementEvents", True):
        excluded = {catalog.prefix_for_source(s) for s in sel.get("ExcludeManagementEventSources") or []}
        out.append(Selector("management", read, write, None, excluded))
    for d in sel.get("DataResources") or []:
        values = as_list(d.get("Values"))
        everything = any(v.count(":") <= 2 or v.endswith(":::") for v in values)
        out.append(Selector(d["Type"], read, write, None if everything else values))
    return out


def _advanced(sel: dict) -> list[Selector]:
    kind, read, write, prefixes, excluded = None, True, True, None, set()
    for f in sel.get("FieldSelectors") or []:
        name = f.get("Field")
        if name == "eventCategory":
            kind = "management" if f.get("Equals") == ["Management"] else kind
        elif name == "resources.type" and len(f.get("Equals") or []) == 1:
            kind = f["Equals"][0]
        elif name == "readOnly" and f.get("Equals"):
            read, write = f["Equals"] == ["true"], f["Equals"] == ["false"]
        elif name == "resources.ARN" and f.get("StartsWith") and not set(f) - {"Field", "StartsWith"}:
            prefixes = f["StartsWith"]
        elif name == "resources.ARN" and f.get("Equals") and not set(f) - {"Field", "Equals"}:
            prefixes = f["Equals"]
        elif name == "eventSource" and f.get("NotEquals") and not set(f) - {"Field", "NotEquals"}:
            excluded = {catalog.prefix_for_source(s) for s in f["NotEquals"]}
        else:
            return []  # a filter we do not model may hide events, so claim nothing from it
    return [Selector(kind, read, write, prefixes, excluded)] if kind else []


def from_selectors(doc: dict, source: str) -> Coverage:
    """`doc` is the output of `aws cloudtrail get-event-selectors`, and may hold that of `get-trail` too."""
    sels = [s for raw in doc.get("EventSelectors") or [] for s in _basic(raw)]
    sels += [s for raw in doc.get("AdvancedEventSelectors") or [] for s in _advanced(raw)]
    trail = doc.get("Trail") or next(iter(doc.get("trailList") or []), {})
    if trail.get("IncludeGlobalServiceEvents") is False:
        for s in sels:
            s.excluded = {*s.excluded, "iam", "sts", "cloudfront"}
    known = "IsMultiRegionTrail" in trail
    home = (trail.get("HomeRegion") or "") if known and not trail["IsMultiRegionTrail"] else None
    return Coverage(sels, source, home, known)


def from_file(path: Path) -> Coverage:
    return from_selectors(textfile.load(path), str(path))


def from_terraform(attrs: dict, address: str) -> Coverage:
    """Read an aws_cloudtrail resource."""
    one = lambda v: (v[0] if v else {}) if isinstance(v, list) else (v or {})
    doc: dict = {"EventSelectors": [], "AdvancedEventSelectors": [], "Trail": {
        "IsMultiRegionTrail": attrs.get("is_multi_region_trail") is True,
        "HomeRegion": attrs.get("home_region") if isinstance(attrs.get("home_region"), str) else "",
        "IncludeGlobalServiceEvents": attrs.get("include_global_service_events") is not False}}
    for s in as_list(attrs.get("event_selector")):
        doc["EventSelectors"].append({
            "ReadWriteType": s.get("read_write_type") or "All",
            "IncludeManagementEvents": s.get("include_management_events", True) is not False,
            "ExcludeManagementEventSources": s.get("exclude_management_event_sources") or [],
            "DataResources": [{"Type": d.get("type"), "Values": d.get("values")}
                              for d in as_list(s.get("data_resource"))]})
    names = {"equals": "Equals", "not_equals": "NotEquals", "starts_with": "StartsWith",
             "not_starts_with": "NotStartsWith", "ends_with": "EndsWith", "not_ends_with": "NotEndsWith"}
    for s in as_list(attrs.get("advanced_event_selector")):
        doc["AdvancedEventSelectors"].append({"FieldSelectors": [
            {"Field": one(f).get("field"), **{names[k]: v for k, v in one(f).items() if k in names and v}}
            for f in as_list(s.get("field_selector"))]})
    if not doc["EventSelectors"] and not doc["AdvancedEventSelectors"]:
        doc["EventSelectors"] = [{}]
    return from_selectors(doc, address)
