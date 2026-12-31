"""Results in the forms that automatic checks on a pull request can show."""
from __future__ import annotations

import re
from xml.sax.saxutils import escape, quoteattr


def _xml(text: str) -> str:
    """XML allows no control characters, not even written as escapes."""
    return re.sub(r"[^\t\n\r\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "", text)


def junit(results: list[dict]) -> str:
    """JUnit XML, which GitHub, GitLab, Jenkins and others can read. Each result has name, good and detail."""
    lines = [f'<testsuite name="faultline" tests="{len(results)}" failures="{sum(not r["good"] for r in results)}">']
    for r in results:
        name = f'  <testcase classname="faultline" name={quoteattr(_xml(r["name"]))}'
        lines.append(name + ("/>" if r["good"] else f'><failure message={quoteattr(_xml(r["detail"]))}>{escape(_xml(r["detail"]))}</failure></testcase>'))
    return "\n".join(['<?xml version="1.0" encoding="UTF-8"?>', *lines, "</testsuite>", ""])


def _cell(text: str) -> str:
    return " ".join(str(text).split()).replace("|", "\\|").replace("<", "&lt;")


def tests_markdown(results: list[dict]) -> str:
    bad = [r for r in results if not r["good"]]
    lines = ["### Faultline: old failures", "", f"**{len(results) - len(bad)} of {len(results)} stay fixed.**", ""]
    if bad:
        lines += ["| Came back | Result |", "|---|---|", *(f"| {_cell(r['name'])} | {_cell(r['detail'])} |" for r in bad), ""]
    return "\n".join(lines) + "\n"


def amount(value: float, currency: str = "$") -> str:
    """Money with enough digits to tell small prices apart."""
    digits = 2 if value >= 1 else 4 if value >= 0.01 or value == 0 else 6
    return f"{currency}{value:.{digits}f}"


def by_scenario(c: dict) -> list[tuple[str, int, int, int]]:
    """For every kind of task: how many passed before and after, and how many there are."""
    groups: dict[str, list[dict]] = {}
    for pair in c.get("pairs") or []:
        if pair.get("scenario") is not None:
            groups.setdefault(pair["scenario"], []).append(pair)
    return [(name, sum(p["before"]["passed"] for p in g), sum(p["after"]["passed"] for p in g), len(g)) for name, g in sorted(groups.items())]


def comparison_markdown(c: dict) -> str:
    before, after = c["before"], c["after"]
    rows = [("Passed", *(f"{s['passed']} of {s['total']}" for s in (before, after))),
            ("Seconds per run", *(f"{s['seconds']:.1f}" for s in (before, after))),
            ("Tokens per run", *(f"{s['tokens']:,.0f}" for s in (before, after)))]
    if "cost" in before and "cost" in after:
        rows.append(("Cost per run", *(amount(s["cost"], s["currency"]) for s in (before, after))))
    lines = [f"### Faultline: {_cell(c['change'] or 'before and after')}", "", f"**{c['verdict']}** {len(c['better'])} tasks newly pass, "
             f"{len(c['worse'])} newly fail (p = {c['p_value']:.2g}).", "", "| | Before | After |", "|---|---|---|",
             *(f"| {a} | {b} | {d} |" for a, b, d in rows), ""]
    if groups := by_scenario(c):
        lines += ["| Kind of task | Before | After |", "|---|---|---|", *(f"| {_cell(name)} | {was} of {n} | {now} of {n} |" for name, was, now, n in groups), ""]
    if c["worse"]:
        lines += ["<details><summary>Newly failing</summary>", "", *(f"- {_cell(w['reason'])}" for w in c["worse"][:50]), "", "</details>", ""]
    return "\n".join(lines) + "\n"
