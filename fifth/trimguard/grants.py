"""Roles handed to identities: what Google Cloud and Azure have in common.

Both clouds grant a named role to an identity on a scope, where AWS attaches a policy text.
Each cloud module says which roles exist, what its logs can show and how a smaller role is
written. Judging, rewriting and checking happen here, the same way for both.
"""
from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field, replace

from . import hcl, marks, waits
from .iam import Statement, match_action, severe
from .refine import (
    ASSUMED,
    BLIND,
    KEEP,
    KEEP_MARK,
    QUIET_DAYS,
    UNUSED,
    USED,
    Change,
    Decision,
    Edit,
    Skipped,
    _cut_block,
    _edit_list,
    _line_indent,
)
from .tfmodel import is_unknown, plain

DATA = "data"  # marks a statement about the data inside resources
EMPTY: tuple = ((), ())
NOT_SEEN = "the logs would show it, and it never appears"


@dataclass(eq=False)
class Role:
    """What a role allows. `planes` keeps managing things apart from touching the data in them."""
    key: str
    title: str
    planes: tuple = EMPTY  # (control statements, data statements)
    broad: bool = False  # Owner, Editor and the like: whoever granted it named no service
    row: dict | None = None  # the Terraform resource, when the role is written in this code
    hold: str = ""

    @property
    def statements(self) -> list[Statement]:
        return [s for plane in self.planes for s in plane]


@dataclass(eq=False)
class Grant:
    """One Terraform block that gives a role to one or more identities."""
    rows: list
    role: str = ""
    principals: list = field(default_factory=list)
    hold: str = ""

    @property
    def block(self):
        return self.rows[0]["block"]

    @property
    def file(self) -> str:
        return self.block.file

    @property
    def line(self) -> int:
        return self.rows[0]["line"]

    @property
    def owners(self) -> list[str]:
        return sorted(r["address"] for r in self.rows)

    @property
    def name(self) -> str:
        first = self.rows[0]
        return plain(first["address"]) if len({plain(r["address"]) for r in self.rows}) == 1 else \
            f"{first['type']}.{first['name']} ({len({plain(r['address']) for r in self.rows})} times)"


KINDS = ("grant", "delete-grant", "role")  # of change


class Model:
    """The roles and grants of one cloud, as written in a Terraform project."""
    cloud = ""
    title = ""
    unit = ""  # what one log covers

    def __init__(self, project):
        self.project = project
        self.roles: dict[str, Role] = {}
        self.grants: list[Grant] = []
        self.notes: list[str] = []
        self.coverage = None  # set once the logs and the evidence have been read
        self.rows = defaultdict(list)
        for r in project.resources:
            self.rows[r["type"]].append(r)
        self.collect()

    # Each cloud fills these in.
    def collect(self): ...

    def role(self, key: str) -> Role | None:
        return self.roles.get(key)

    def expand(self, statements) -> frozenset:
        """Every known permission these statements allow."""
        raise NotImplementedError

    @staticmethod
    def service(name: str) -> str:
        raise NotImplementedError

    @staticmethod
    def is_write(name: str) -> bool:
        raise NotImplementedError

    def place(self, row) -> tuple[str, str]:
        """(project or subscription a grant works in, why that is doubtful). An empty place is an unknown one."""
        raise NotImplementedError

    def provider_place(self, row, kinds) -> tuple[bool, str]:
        """(does the block name a provider of its own, where that provider works)"""
        a = row["block"].attrs.get("provider")
        if a is None or row["module"] is not row["module"].top:
            return a is not None, ""
        kind, _, alias = self.project.texts[row["block"].file][a.expr.start:a.expr.end].partition(".")
        return True, row["module"].top.provider_place.get((kind.strip('"'), alias.strip('"')), "") if kind in kinds else ""

    def blocks(self, rows) -> list[list]:
        """Rows that come from the same block of code, such as the items of a for_each."""
        found = defaultdict(list)
        for r in rows:
            found[r["block"].file, r["block"].start].append(r)
        return list(found.values())

    def shared(self, row) -> bool:
        """Is this file used by more than one module call?"""
        return len({plain(m.address) for m in self.project.modules if m.path == row["module"].path}) > 1

    def repeated(self, rows) -> bool:
        """Does one place get several resources from this block? One for each place the code runs in is no problem."""
        return len({plain(r["address"]) for r in rows}) > 1 or self.shared(rows[0])

    def join(self):
        """One role for all the places the same code runs in, so that it is judged by everybody who holds it."""
        first = {}
        for key, role in self.roles.items():
            if role.row:
                here = first.setdefault((role.row["block"].file, plain(role.row["address"])), role)
                if not here.hold and not all(map(same, here.planes, role.planes)):
                    here.hold = "it holds other permissions in different places; change it by hand"
                self.roles[key] = here

    def meant(self, key: str) -> str:
        """The key under which `join` put a role."""
        return self.roles[key].key if key in self.roles else key

    def names(self, role: Role) -> tuple[frozenset, frozenset]:
        return tuple(self.expand(p) if p else frozenset() for p in role.planes)

    def view(self, changes=()) -> list[tuple[Grant, list, Role]]:
        """[(grant, statements, role)] before or after the accepted changes."""
        swap = {id(c.source): c for c in changes if not c.blocked and c.cloud == self.cloud}
        off = {p for c in changes if not c.blocked and c.kind == "quarantine" for p in c.principals}
        out = []
        for g in self.grants:
            if off & set(g.principals):
                g = replace(g, principals=[p for p in g.principals if p not in off])
            role = self.role(g.role)
            c = swap.get(id(g)) or (swap.get(id(role)) if role else None)
            if role or c:
                out.append((g, c.after if c else role.statements, role))
        return out


class RoleRefiner:
    """Judge every granted permission and plan the smallest role the evidence supports."""

    def __init__(self, model: Model, usage, coverage, settings):
        self.m, self.usage, self.coverage, self.cfg = model, usage, coverage, settings
        self.by_principal = {p: set(a) for p, a in usage.by_principal().items()}
        self.changes: list[Change] = []
        self.skipped: list[Skipped] = []
        self.where: list[str] = []  # doubts about where the grant at hand works

    def run(self):
        custom = defaultdict(list)
        for g in self.m.grants:
            role = self.m.role(g.role)
            reason = g.hold or (role.hold if role else f"the role {g.role} is not in the list this tool ships with "
                                                       "or in this code")
            if role and role.row:
                custom[role.key].append((g, g.hold))
            elif reason:
                self.skipped.append(Skipped(g.name, reason))
            elif not self._gate(f"{g.name} ({role.title})", g.block, g.principals, [g]):
                self._grant(g, role)
        for key, held in custom.items():
            self._custom(self.m.role(key), held)
        for key, role in self.m.roles.items():
            if role.row and key not in custom:
                self.skipped.append(Skipped(role.row["address"], "nobody in this code holds this role"))
        return self

    # ---- evidence ---------------------------------------------------------
    def _gate(self, title, block, principals, held) -> bool:
        """True when there is a reason to leave it alone before looking at its permissions."""
        text = self.m.project.texts[block.file]
        above = text[text.rfind("\n", 0, max(0, text.rfind("\n", 0, block.start))) + 1:block.end]
        inside = [text[a:b] for a, b in _lists(block)]  # a mark in a list is about one permission, not the whole role
        now = self.cfg.now()
        if marks.active(above, now) > sum(marks.active(x, now) for x in inside):
            self.skipped.append(Skipped(title, "it is marked trimguard:keep"))
            return True
        for p in principals:
            if any(re.fullmatch(".*".join(map(re.escape, k.split("*"))), n) for k in self.cfg.keep_principals
                   for n in (p, p.split(":", 1)[-1])):
                self.skipped.append(Skipped(title, f"{p} is on your keep list"))
                return True
        if not any(self.by_principal.get(p) or self.usage.unmapped.get(p) or self.coverage.tracked(p)
                   for p in principals):
            who = ", ".join(self.m.label(p) for p in principals) or "nobody"
            self.skipped.append(Skipped(title, f"{who} made no call the logs could show. Confirm it is not an "
                                        "emergency or yearly identity, then remove it by hand", "unused-principal"))
            return True
        # An identity can be busy in one project and hold a role in another. Only that other log tells about the role.
        found = [self.m.place(r) for g in held for r in g.rows]
        dark = sorted({p for p, _ in found if p} - self.usage.regions)
        if dark and self.usage.regions:
            self.skipped.append(Skipped(title, f"it works in {', '.join(dark)}, and the logs given hold nothing from "
                                               f"there. Add the logs of that {self.m.unit}"))
            return True
        self.coverage.places = tuple(sorted({p for p, _ in found}))
        self.where = sorted({why for _, why in found if why})
        if dark:
            self.where.append(f"no logs were given, only other evidence. Make sure it is about {', '.join(dark)}")
        return False

    def judge(self, names, principals, broad: bool, marked=()) -> list[Decision]:
        used = set().union(*(self.by_principal.get(p, set()) for p in principals))
        unmapped = {s for p in principals for s in self.usage.unmapped.get(p, ())}
        busy = {self.m.service(a) for a in used}
        out = []
        for a in sorted(names):
            if a in used:
                keys = [(p, a, None) for p in principals if (p, a, None) in self.usage.seen]
                out.append(Decision(a, USED, "seen in the logs", sum(self.usage.seen[k] for k in keys),
                                    max(self.usage.last[k] for k in keys)))
                continue
            if any((p, a, None) in self.usage.refused for p in principals):
                # Granted now, refused before: it has just been given back, or the role is new.
                out.append(Decision(a, KEEP, "it was refused at some point in this log, so somebody needs it"))
                continue
            if any(match_action(k, a) for k in marked):
                out.append(Decision(a, KEEP, "it is marked trimguard:keep"))
                continue
            if any(match_action(k, a) for k in self.cfg.keep_actions):
                out.append(Decision(a, KEEP, "kept by your settings"))
                continue
            told = self.coverage.told(a, principals)
            if told:  # the cloud's own record of permission checks, or a service that is switched off
                out.append(Decision(a, *told))
                continue
            svc = self.m.service(a)
            if svc in unmapped:
                out.append(Decision(a, BLIND, f"the logs hold {svc} calls this tool could not match to a permission"))
                continue
            seen, why = self.coverage.sees(a, principals, used)
            if seen:
                out.append(Decision(a, UNUSED, why or NOT_SEEN))
            elif broad and svc not in busy and not self.coverage.keeps(a):
                out.append(Decision(a, ASSUMED, f"a broad role grants it, nobody named {svc}, and no {svc} activity "
                                                f"was seen ({why})"))
            else:
                out.append(Decision(a, BLIND, why))
        return out

    # ---- grants of roles the cloud provides -------------------------------
    def _grant(self, g: Grant, role: Role):
        title = f"{g.name} ({role.title})"
        planes = self.m.names(role)
        decisions = [self.judge(n, g.principals, role.broad) for n in planes]
        kept = tuple(frozenset(d.action for d in ds if d.verdict in (USED, BLIND, KEEP)) for ds in decisions)
        flat = [d for ds in decisions for d in ds]
        gone = [d.action for d in flat if d.verdict in (UNUSED, ASSUMED)]
        if not any(kept):
            self._delete(g, role, title, flat)
            return
        if not any(map(self.m.is_write, gone)) or (
                len(flat) < 50 and len(gone) < len(flat) / 2 and not any(map(severe, gone))):
            self.skipped.append(Skipped(title, "this role is already close to what is used", "nothing-to-do"))
            return
        change = self._change(g, title, g.block, g.principals, role, flat)
        smaller = self.m.smaller(role, planes, kept)
        try:
            if smaller:
                change.edits = self.m.write_known(g, smaller)
                after = smaller.planes
                change.notes.append(f"{smaller.title} is a role the cloud provider keeps up to date. It holds "
                                    "everything that is kept and nothing more that can change something.")
            else:
                after, change.edits, notes, change.lives_in = self.m.write_new(
                    g, role, kept, {d.action for d in flat if d.verdict == USED})
                change.notes += notes
        except ValueError as err:
            after, change.blocked = tuple(self.m.shrink(role, kept)), str(err)
        change.notes.append("Terraform removes the old grant and adds the new one. There can be a few seconds between "
                            "the two steps, so apply it in a quiet moment.")
        self._finish(change, role.planes, after)

    def _delete(self, g, role, title, decisions):
        change = self._change(g, title, g.block, g.principals, role, decisions)
        change.kind = "delete-grant"
        text = self.m.project.texts
        word = re.compile(rf"\b{re.escape(g.rows[0]['type'])}\.{re.escape(g.rows[0]['name'])}\b")
        if any(word.search(text[f]) for f in g.rows[0]["module"].files()):
            change.blocked = "nothing in it is used, but other code refers to it; remove it by hand"
        change.edits = [_cut_block(text[g.file], g.block)]
        self._finish(change, role.planes, EMPTY)

    # ---- roles written in this code ---------------------------------------
    def _custom(self, role: Role, held):
        title = f"{role.row['address']} ({role.title})"
        reason = role.hold or next((h for _, h in held if h), "")
        if reason:
            self.skipped.append(Skipped(title, reason))
            return
        principals = sorted({p for g, _ in held for p in g.principals})
        if self._gate(title, role.row["block"], principals, [g for g, _ in held]):
            return
        planes = self.m.names(role)
        stay = marked(self.m.project.texts[role.row["block"].file], role.row["block"], self.cfg.now())
        decisions = [self.judge(n, principals, role.broad, stay) for n in planes]
        kept = tuple(frozenset(d.action for d in ds if d.verdict in (USED, BLIND, KEEP)) for ds in decisions)
        flat = [d for ds in decisions for d in ds]
        if not any(kept):
            for g, _ in held:
                self._delete(g, role, f"{g.name} ({role.title})", flat)
            return
        after = self.m.shrink(role, kept)
        if after == role.planes:
            self.skipped.append(Skipped(title, "nothing in it can be shown to be unused", "nothing-to-do"))
            return
        change = self._change(role, title, role.row["block"], principals, role, flat)
        change.kind = "role"
        change.notes.append("Only the grants in this code were looked at. If the role is also given out by hand or in "
                            "other code, check those too.")
        try:
            change.edits = self.m.write_custom(role, after)
        except ValueError as err:
            change.blocked = str(err)
        self._finish(change, role.planes, after)

    def _change(self, source, title, block, principals, role, decisions) -> Change:
        text = self.m.project.texts[block.file]
        return Change(title, block.file, text.count("\n", 0, block.start) + 1, list(principals), [], [], [], decisions,
                      0, kind="grant", source=source, cloud=self.m.cloud)

    def _finish(self, change: Change, before: tuple, after: tuple):
        change.pairs = [(list(old), list(new)) for old, new in zip(before, after)]
        change.before = [s for old, _ in change.pairs for s in old]
        change.after = [s for _, new in change.pairs for s in new]
        u = self.usage
        if u.days < self.cfg.min_days:
            change.review.append(waits.later(f"the logs cover {u.days:.0f} days, less than the {self.cfg.min_days:.0f} you "
                                             "asked for", waits.after(u.start, self.cfg.min_days)))
        if u.malformed:
            change.review.append(f"{u.malformed} log entries or files could not be read, so evidence may be missing")
        if u.nameless:
            change.review.append(f"{u.nameless} calls do not say who made them")
        gap, last, back = u.silence()
        if gap > QUIET_DAYS:
            change.review.append(f"the log holds nothing at all for {gap} days after {last}, until {back}. Logging may "
                                 "have been off, or files may be missing")
        change.review += self.where + self.coverage.doubts(change, self.cfg.min_days)
        for p in self.coverage.places:
            first = u.shown_since.get(f"activity in {p}")
            if first and u.since(first) < min(self.cfg.min_days, u.days * 0.9):
                change.review.append(f"entries from {p} only appear from {first[:10]}")
        assumed = {d.action for d in change.decisions if d.verdict == ASSUMED}
        if assumed:
            change.review.append(waits.give(
                f"{len(assumed)} permissions in {len({self.m.service(a) for a in assumed})} services came only with a "
                "broad role and were dropped because the service showed no activity, which these logs cannot fully "
                f"prove. {self.coverage.settle}", "Google's policy insights (--evidence)" if self.m.cloud == "gcp" else ""))
        self.changes.append(change)


# ---- help for writing ----------------------------------------------------------
def named_statement(names, subtract=(), plane: int = 0) -> list[Statement]:
    """Permissions as statements, so that every cloud goes through the same proof. Data work is marked as such."""
    sid = DATA if plane else ""
    out = [Statement("Allow", tuple(names), (), ("*",), sid=sid)] if names else []
    return out + ([Statement("Deny", tuple(subtract), (), ("*",), sid=sid)] if names and subtract else [])


def _lists(block) -> list[tuple[int, int]]:
    """Where the written-out lists of a block are, each up to the end of its last line."""
    return [(a.expr.start, a.expr.end) for b in [block, *block.blocks] for a in b.attrs.values()
            if a.expr.kind == "tup"]


def _comments(text: str, node) -> dict[int, str]:
    """{index: comment} for the entries of a list marked trimguard:keep, on their own line or the line above."""
    out = {}
    for i, n in enumerate(node.items):
        stop = min(x for x in (text.find("\n", n.end), node.end, *(m.start for m in node.items[i + 1:i + 2])) if x >= 0)
        above = text[text.rfind("\n", 0, max(0, text.rfind("\n", 0, n.start))) + 1:n.start].strip()
        for part in (text[n.end:stop].lstrip(" ,"), above.split("\n")[0].strip()):
            if KEEP_MARK in part and part.startswith(("#", "//", "/*")):
                out[i] = part.strip()
                break
    return out


def marked(text: str, block, today) -> list[str]:
    """Permissions a person, or an earlier give-back, marked to stay."""
    found = [a.expr for b in [block, *block.blocks] for a in b.attrs.values() if a.expr.kind == "tup"]
    return [e.items[i].value for e in found for i, note in _comments(text, e).items()
            if marks.active(note, today) and e.items[i].kind == "lit"]


def replace_list(project, attr, file: str, names: list[str], given: dict | None = None) -> Edit:
    """New text for a list of permissions. Entries that stay keep their place and their comments.
    The ones in `given`, with the day they were refused, were given back. A mark makes the next run leave them alone."""
    text = project.texts[file]
    if attr.expr.kind != "tup" or any(n.kind != "lit" for n in attr.expr.items):
        raise ValueError(f"{attr.name} is computed, not written out")
    order = [n.value for n in attr.expr.items]
    names = [n for n in order if n in names] + sorted(set(names) - set(order))
    if not names:
        return Edit(file, attr.expr.start, attr.expr.end, "[]")
    spelled = {n.value: text[n.start:n.end] for n in attr.expr.items}
    lines = [spelled.get(n) or hcl.quote(n) for n in names]
    pad = _line_indent(text, attr.start)
    notes = {order[i]: c for i, c in _comments(text, attr.expr).items()}
    notes |= {n: f"# {marks.given_back(when)}" for n, when in (given or {}).items()}
    if set(names) - set(order) and notes:
        rows = "".join(f"{pad}  {x},{' ' + notes[n] if n in notes else ''}\n" for n, x in zip(names, lines))
        return Edit(file, attr.expr.start, attr.expr.end, f"[\n{rows}{pad}]")
    return Edit(file, attr.expr.start, attr.expr.end, _edit_list(text, attr.expr, lines, pad, True))


def fresh_name(module, rtype: str, base: str) -> str:
    """A resource name that is still free in this module."""
    name, n = f"{base}_least_privilege", 2
    while (rtype, name) in module.resources:
        name, n = f"{base}_least_privilege_{n}", n + 1
    return name


def copied(project, block, name: str) -> str:
    """The author's own expression for an argument, or nothing when it is not set."""
    a = block.attrs.get(name)
    if a is None:
        return ""
    text = project.texts[block.file][a.expr.start:a.expr.end]
    if re.search(r"\b(each|count)\.", text):
        raise ValueError(f"{name} differs per item of a loop, so one new role cannot serve them all")
    return text


def string_list(value) -> list[str] | None:
    """A list of plain strings, or None when part of it is only known to Terraform."""
    items = value if isinstance(value, (list, tuple)) else [value] if value is not None else []
    return None if any(not isinstance(x, str) or is_unknown(x) for x in items) else list(items)


def same(a, b) -> bool:
    def norm(statements):
        return sorted((s.effect, sorted(x.lower() for x in s.actions)) for s in statements if s.actions)
    return norm(a) == norm(b)


def check(again: Model, changes):
    """The edited files, read back from disk, must say exactly what was planned."""
    grants = {o: g for g in again.grants for o in g.owners}
    for c in changes:
        if c.kind == "role":
            row = next((r for r in again.roles.values() if r.row and r.row["address"] == c.source.row["address"]), None)
            found = row
        else:
            here = [grants.get(o) for o in c.source.owners]
            if c.kind == "delete-grant":
                c.blocked = c.blocked or ("the grant is still there after the edit" if any(here) else "")
                continue
            if None in here or len({g.role for g in here}) != 1 or \
                    sorted({p for g in here for p in g.principals}) != sorted(c.principals):
                c.blocked = "the edited grant could not be read back"
                continue
            found = again.role(here[0].role)
        if found is None or not all(same(a, b) for a, (_, b) in zip(found.planes, c.pairs)):
            c.blocked = "the edited file does not say what was planned"
            continue
        c.pairs = [(old, list(new)) for (old, _), new in zip(c.pairs, found.planes)]
