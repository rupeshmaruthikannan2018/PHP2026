"""Prove with an SMT solver that a new policy never allows anything the old one did not.

The question put to Z3 is "is there any request the new policy allows and the old one
refuses?". Only the answer "no such request exists" (unsat) counts as a proof; a timeout
does not. Actions and resources are strings, so the proof covers every possible ARN, not
a sample. A condition is an unknown yes/no value that is the same for the same text, which
can only make the proof harder to pass, never easier.
"""
from __future__ import annotations

import re
import time

import z3

from .iam import Statement, covers


def _glob(pattern: str, fold: bool):
    """Regular expression for an IAM pattern. Policy variables stay as literal text."""
    if fold:
        pattern = pattern.lower()
    parts = []
    for piece in re.split(r"(\*|\?)", pattern):
        if piece == "*":
            parts.append(z3.Full(z3.ReSort(z3.StringSort())))
        elif piece == "?":
            parts.append(z3.AllChar(z3.ReSort(z3.StringSort())))
        elif piece:
            parts.append(z3.Re(z3.StringVal(piece)))
    if not parts:
        return z3.Re(z3.StringVal(""))
    return parts[0] if len(parts) == 1 else z3.Concat(*parts)


def _member(var, patterns, fold):
    if "*" in patterns:
        return z3.BoolVal(True)
    exact = [p.lower() if fold else p for p in patterns if "*" not in p and "?" not in p]
    terms = [var == z3.StringVal(p) for p in exact]
    terms += [z3.InRe(var, _glob(p, fold)) for p in patterns if "*" in p or "?" in p]
    return z3.Or(*terms) if terms else z3.BoolVal(False)


def _applies(s: Statement, action, resource):
    act = z3.Not(_member(action, s.not_actions, True)) if s.not_actions else _member(action, s.actions, True)
    res = z3.Not(_member(resource, s.not_resources, False)) if s.not_resources else \
        _member(resource, s.resources, False)
    cond = z3.Bool("condition " + s.condition) if s.condition else z3.BoolVal(True)
    return z3.And(act, res, cond)


def _allowed(statements, action, resource):
    allow = [_applies(s, action, resource) for s in statements if s.effect == "Allow"]
    deny = [_applies(s, action, resource) for s in statements if s.effect == "Deny"]
    return z3.And(z3.Or(*allow) if allow else z3.BoolVal(False),
                  z3.Not(z3.Or(*deny)) if deny else z3.BoolVal(True))


def _ask(question, timeout_ms):
    solver = z3.Solver()
    solver.set("timeout", max(1, int(timeout_ms)))
    solver.add(question)
    answer = solver.check()
    return answer, solver.model() if answer == z3.sat else None


def _by_action(statements) -> list[tuple]:
    """[(old Allow statement, its plain action names, its wildcard action patterns)]"""
    out = []
    for s in statements:
        if s.effect == "Allow" and not s.not_actions:
            names = {x.lower() for x in s.actions}
            wild = sorted(x for x in names if "*" in x or "?" in x)
            out.append((s, names - set(wild), wild))
    return out


def _inside_one(a: str, r, s: Statement, olds, action, resource, asked: dict, deadline) -> bool:
    """Is this action and resource pattern proved to lie inside one old Allow statement?

    A far smaller question than the whole old policy. `covers` only picks what is worth
    asking about; Z3 gives the answer.
    """
    exact = "*" not in a and "?" not in a
    act = z3.StringVal(a) if exact else action
    for n, (old, plain, wild) in enumerate(olds):
        if old.condition not in ("", s.condition):
            continue
        near = [a] if a in plain else [x for x in wild if covers(x, a)]
        if not near:
            continue
        # Fewer old actions and resources than there really are can only make the proof harder.
        same_action = z3.simplify(z3.And(_member(act, [a], True), z3.Not(_member(act, near[:1], True))))
        key = (n, r, same_action.sexpr())
        if key not in asked:
            left = (deadline - time.perf_counter()) * 1000
            if old.not_resources:
                res = z3.Not(_member(resource, old.not_resources, False))
            else:
                res = _member(resource, [x for x in old.resources if covers(x, r)][:1], False)
            other_resource = z3.simplify(z3.And(_member(resource, [r], False), z3.Not(res)))
            asked[key] = all(z3.is_false(q) or _ask(q, min(500, left))[0] == z3.unsat
                             for q in (same_action, other_resource))
        if asked[key]:
            return True
    return False


def _piecewise(question, s: Statement, action, resource, timeout_ms, olds=()):
    """The same question, asked once per action and resource pattern of the statement.

    Together the pieces cover everything the statement allows, so "no" to each is "no" to all.
    `olds` come from `_by_action`, and are given only when every old Deny is still in force.
    """
    if s.not_actions:
        return _ask(question, timeout_ms)
    deadline = time.perf_counter() + timeout_ms / 1000
    asked: dict = {}
    alone: dict = {}
    for a in s.actions:
        a = a.lower()
        exact = "*" not in a and "?" not in a
        core = z3.simplify(z3.substitute(question, (action, z3.StringVal(a)))) if exact else question
        named = action == z3.StringVal(a) if exact else _member(action, [a], True)
        for r in s.resources or (None,):
            if r is not None and _inside_one(a, r, s, olds, action, resource, alone, deadline):
                continue
            piece = core if r is None else z3.And(_member(resource, [r], False), core)
            if exact and any(piece.eq(x) for x in asked.get(piece.hash(), ())):
                continue  # another action met exactly the same old statements
            left = (deadline - time.perf_counter()) * 1000
            if left <= 0:
                return z3.unknown, None
            answer, m = _ask(z3.And(named, piece), left)
            if answer != z3.unsat:
                return answer, m
            if exact:
                asked.setdefault(piece.hash(), []).append(piece)
    return z3.unsat, None


def never_wider(before: list[Statement], after: list[Statement], timeout_ms: int = 20000) -> dict:
    """{'proved': bool, 'counterexample': {...} | None, 'reason': str, 'ms': int}"""
    started = time.perf_counter()
    action, resource = z3.String("action"), z3.String("resource")
    result = {"proved": True, "counterexample": None, "reason": ""}
    old = _allowed(before, action, resource)
    denies = [s for s in after if s.effect == "Deny"]
    known = set(before)
    denies_kept = {x for x in before if x.effect == "Deny"} <= set(denies)
    olds = _by_action(before) if denies_kept else []
    # One question per new Allow statement: smaller questions, same meaning.
    for s in after:
        if s.effect != "Allow" or (s in known and denies_kept):
            continue
        # Most policies are settled by small questions, one per action and resource.
        alone, deadline = {}, time.perf_counter() + timeout_ms / 1000
        if olds and s.actions and s.resources and all(
                _inside_one(a.lower(), r, s, olds, action, resource, alone, deadline)
                for a in s.actions for r in s.resources):
            continue
        question = z3.And(_allowed([s, *denies], action, resource), z3.Not(old))
        answer, m = _ask(question, min(2000, timeout_ms))
        if answer == z3.unknown:
            answer, m = _piecewise(question, s, action, resource, timeout_ms, olds)
        if answer == z3.unsat:
            continue
        result["proved"] = False
        if answer == z3.sat:
            result["counterexample"] = {
                "action": m.eval(action, model_completion=True).as_string(),
                "resource": m.eval(resource, model_completion=True).as_string()}
            result["reason"] = "the new policy would allow something the old one does not"
        else:
            result["reason"] = f"no answer within {timeout_ms // 1000} s"
        break
    result["ms"] = round((time.perf_counter() - started) * 1000)
    return result


def _rule_applies(rule: dict, verb, group, resource, name, url):
    any_of = lambda var, vals: z3.BoolVal(True) if "*" in vals else (
        z3.Or(*[var == z3.StringVal(v) for v in vals]) if vals else z3.BoolVal(False))
    parts = [any_of(verb, rule.get("verbs") or [])]
    if rule.get("nonResourceURLs"):
        parts.append(url != "")
        parts.append(z3.Or(*[z3.PrefixOf(z3.StringVal(u[:-1]), url) if u.endswith("*") else url == z3.StringVal(u)
                             for u in rule["nonResourceURLs"]]))
        return z3.And(*parts)
    res = rule.get("resources") or []
    parts.append(url == "")
    parts.append(any_of(group, rule.get("apiGroups") or []))
    parts.append(z3.Or(any_of(resource, res),
                       *[z3.SuffixOf(z3.StringVal(r[1:]), resource) for r in res if r.startswith("*/")]))
    if rule.get("resourceNames"):
        parts.append(any_of(name, rule["resourceNames"]))
    return z3.And(*parts)


def rbac_never_wider(before: list[dict], after: list[dict], timeout_ms: int = 20000) -> dict:
    """The same question for Kubernetes rules."""
    started = time.perf_counter()
    names = ("verb", "group", "resource", "name", "url")
    v = [z3.String(n) for n in names]
    solver = z3.Solver()
    solver.set("timeout", timeout_ms)
    solver.add(z3.Or(*[_rule_applies(r, *v) for r in after]) if after else z3.BoolVal(False))
    solver.add(z3.Not(z3.Or(*[_rule_applies(r, *v) for r in before])) if before else z3.BoolVal(True))
    answer = solver.check()
    result = {"proved": answer == z3.unsat, "counterexample": None, "reason": ""}
    if answer == z3.sat:
        m = solver.model()
        result["counterexample"] = {n: m.eval(x, model_completion=True).as_string() for n, x in zip(names, v)}
        result["reason"] = "the new rules would allow something the old ones do not"
    elif answer == z3.unknown:
        result["reason"] = "the solver gave no answer in time"
    result["ms"] = round((time.perf_counter() - started) * 1000)
    return result
