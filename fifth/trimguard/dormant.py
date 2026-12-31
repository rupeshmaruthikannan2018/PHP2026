"""Identities nobody uses at all, and a quarantine that switches one off without deleting it."""
from __future__ import annotations

import re
import tempfile
from collections import defaultdict
from pathlib import Path

from . import gcp, marks, repair
from .iam import Statement, expand, parse_policy
from .refine import Change, Edit, Skipped, _cut_block, log_doubts
from .tfmodel import in_json, is_unknown, plain, several

MARK = "trimguard:quarantine"
NAME = "trimguard-quarantine"
DENY = Statement("Deny", ("*",), (), ("*",))
BLOCK = '''

# {mark}: no use in the logs up to {until}. Delete this block to give the access back.
resource "aws_iam_{kind}_policy" "{name}" {{
{loop}  name   = "{policy}"
  {kind:<6} = {target}
  policy = jsonencode({{
    Version   = "2012-10-17"
    Statement = [{{ Effect = "Deny", Action = "*", Resource = "*" }}]
  }})
}}'''


def _off(statements) -> bool:
    return any(s.effect == "Deny" and "*" in s.actions and "*" in s.resources and not s.condition for s in statements)


def _aws(project, usage, coverage, cfg) -> list[dict]:
    used = {p for p, _, _ in usage.seen} | set(usage.unmapped)
    worn = set(usage.worn) | {r for _, a, r in usage.seen if a.startswith("sts:AssumeRole") and r}
    managed = defaultdict(list)
    for m in project.managed:
        managed[m.principal].append(m.policy_arn)
    from .catalog import managed_policies
    out = []
    for arn, p in project.principals.items():
        if p.kind == "group" or is_unknown(p.name) or arn in used or arn in worn or cfg.last_accessed.get(arn):
            continue
        held = [v for h in [p, *(project.principals[g] for g in p.groups)] for d in h.policies for st in d.statements for v in st.values]
        held += [s for h in [arn, *p.groups] for m in managed[h] for s in parse_policy(managed_policies()[m])]
        row = project.resource(p.address)
        out.append({"cloud": "aws", "who": arn, "name": p.name, "kind": p.kind, "row": row, "off": _off(held), "statements": held,
                    "size": len({a for s in held if s.effect == "Allow" for a in expand(s)}), "doubts": log_doubts(usage, coverage)})
    return out


def _gcp(model, usage) -> list[dict]:
    held, meant = defaultdict(set), defaultdict(set)
    for g, statements, role in model.view():
        for p in g.principals:
            held[p] |= model.expand(statements)
            if role:  # a role made for one service brings a few permissions of others along
                named = not role.broad and re.match(r"roles/([a-z]+)\.", role.key)
                meant[p] |= {named[1]} if named else {n.split(".")[0] for n in model.expand(statements)}
    out = []
    for who, row in model.accounts.items():
        if any(p == who for p, _, _ in usage.seen) or who in usage.unmapped or model.coverage.tracked(who):
            continue
        services = defaultdict(list)
        for name in held.get(who, ()):
            services[name.split(".")[0]].append(name)
        dark = sorted(s for s, names in services.items() if not any(
            gcp.kind(n) != gcp.ALWAYS and model.coverage.sees(n, [who], set())[0] for n in names)
            and any(gcp.kind(n) != gcp.ALWAYS for n in names))
        aside = [s for s in dark if s not in meant[who]]
        dark = [s for s in dark if s in meant[who]]
        out.append({"cloud": "gcp", "who": who, "name": model.label(who), "kind": "service account", "row": row,
                    "off": row["values"].get("disabled") is True, "size": len(held.get(who, ())), "dark": dark,
                    "doubts": [f"its role also reaches {', '.join(aside[:4])}, where work leaves no trace in these logs"] if aside else []})
    return out


def _place(row) -> str:
    """In which place, when the same code runs in several."""
    top = row["module"].top
    return f" in {top.address[1:-1]}" if top.address else ""


def _marked(project, row, cfg) -> bool:
    text, block = project.texts[row["file"]], row["block"]
    above = text.rfind("\n", 0, max(0, text.rfind("\n", 0, block.start))) + 1
    return bool(marks.active(text[above:block.end], cfg.now()))


def find(project, usage, coverage, parts, cfg) -> list[dict]:
    """[{who, name, ...}] of the identities in this code that the logs never show."""
    out = _aws(project, usage, coverage, cfg) if usage.events else []
    for name, part in parts.items():
        if name == "gcp" and part.usage.events and part.model:
            out += _gcp(part.model, part.usage)
    days = {"aws": usage, **{n: p.usage for n, p in parts.items()}}
    for d in out:
        u, row = days[d["cloud"]], d["row"]
        kept = any(re.fullmatch(".*".join(map(re.escape, k.split("*"))), n) for k in cfg.keep_principals for n in (d["name"], d["who"]))
        d.update(address=row["address"], file=row["file"], line=row["line"], days=round(u.days), until=u.end[:10])
        d["hold"] = "it is switched off already. When nobody has missed it, delete it from the code" if d["off"] else \
            "it is on your keep list" if kept else "it is marked trimguard:keep" if _marked(project, row, cfg) else \
            f"the logs cover {u.days:.0f} days, less than the {cfg.min_days:.0f} you asked for" if u.days < cfg.min_days else \
            f"the logs would not show its work in {', '.join(d['dark'][:4])}" if d.get("dark") else \
            "it is written in Terraform's JSON form, which this tool reads but does not edit" if in_json(row["file"]) else ""
    unused = {d["address"]: d["hold"] for d in out}
    for d in out:
        if d["hold"]:
            continue
        mine = d["row"]["block"]
        for r in project.resources:  # a loop or a module makes several from one block
            if (r["block"].file, r["block"].start) == (mine.file, mine.start) and unused.get(r["address"], "busy"):
                d["hold"] = f"the same code also makes {plain(r['address'])}{_place(r)}, " + (
                    "which is in use" if r["address"] not in unused else f"and {unused[r['address']]}")
                break
    return sorted(out, key=lambda d: (bool(d["hold"]), -d["size"], d["address"]))


def quarantine(project, found: list[dict], state=None) -> tuple[list[Change], list[Skipped]]:
    """One change for each block of code whose identities are all unused."""
    changes, skipped = [], []
    groups = defaultdict(list)
    for d in found:
        groups[d["row"]["block"].file, d["row"]["block"].start].append(d)
    for (file, _), some in groups.items():
        first = some[0]
        title = "Quarantine " + several(d["address"] for d in some)
        if why := next((d["hold"] for d in some if d["hold"]), ""):
            skipped.append(Skipped(title, why, cloud=first["cloud"]))
            continue
        row, text = first["row"], project.texts[file]
        c = Change(title, file, row["line"], [d["who"] for d in some], [], [], [], [], 0, kind="quarantine", cloud=first["cloud"],
                   proof={"proved": True, "reason": ""}, source=_Source(sorted(d["address"] for d in some)),
                   review=[f"nobody used it in {first['days']} days. Confirm that it is not for emergencies or a yearly job",
                           *first["doubts"]])
        if first["cloud"] == "aws":
            kind, name = first["kind"], _free(row["module"], first["kind"], row["name"])
            here, attrs = f"aws_iam_{kind}.{row['name']}", row["block"].attrs
            loop, target = (f"  for_each = {here}\n\n", "each.value.name") if "for_each" in attrs else \
                (f"  count = length({here})\n\n", f"{here}[count.index].name") if "count" in attrs else ("", f"{here}.name")
            c.edits = [Edit(file, row["block"].end, row["block"].end, BLOCK.format(
                mark=MARK, until=first["until"], kind=kind, name=name, loop=loop, policy=NAME, target=target))]
            old, new = f"aws_iam_{kind}.{row['name']}", f"aws_iam_{kind}_policy.{name}"
            c.source.adds = {new.join(d["address"].rsplit(old, 1)): [(None, [DENY])] for d in some}
            c.before = list(dict.fromkeys(s for d in some for s in d["statements"]))
            c.after = [*c.before, DENY]
            c.notes = [f"Adds one policy that denies everything. The {kind} and its {first['size']:,} permissions stay in the code, "
                       "so deleting the new block gives them back at once."]
        else:
            c.source.keys = {"disabled"}
            try:
                c.edits = repair._terraform(project, row, {("", "disabled"): True})
            except repair.CannotRepair as err:
                skipped.append(Skipped(title, f"it cannot be edited here: {err}", cloud="gcp"))
                continue
            c.notes = ["Switches the account off. Its roles stay, so removing the line `disabled = true` gives them back at once."]
        c.blocked = _check(project, c, some, text, state)
        changes.append(c)
    return changes, skipped


class _Source:
    findings: tuple = ()
    kind = "quarantine"

    def __init__(self, owners):
        self.owners = owners
        self.adds, self.keys = {}, set()  # for the check with Terraform: new addresses, and settings that change


def _free(module, kind: str, base: str) -> str:
    name, n = f"{base}_quarantine", 2
    while (f"aws_iam_{kind}_policy", name) in module.resources:
        name, n = f"{base}_quarantine{n}", n + 1
    return name


def _check(project, c, some, text, state) -> str:
    """Write it to a copy, read that back, and see that these identities are off and nothing else moved."""
    from .refine import apply_edits
    with tempfile.TemporaryDirectory() as tmp:
        try:
            again = repair.reread(project, apply_edits(project.texts, c.edits), Path(tmp) / "tf",
                                   lambda p: project.again(p, state))
        except (ValueError, OSError) as err:
            return f"the edited files could not be read back: {err}"
    mine = set(c.principals)
    for arn, p in project.principals.items():
        now = again.principals.get(arn)
        off = now and _off([v for d in now.policies for st in d.statements for v in st.values])
        was = _off([v for d in p.policies for st in d.statements for v in st.values])
        if now is None or bool(off) != (arn in mine or was):
            return "the edited file does not say what was planned"
    old = {r["address"]: r["values"] for r in project.resources}
    new = {r["address"]: r["values"] for r in again.resources}
    if c.cloud == "gcp" and not all(new[a].get("disabled") is True for a in c.source.owners):
        return "the edited file does not say what was planned"
    moved = [a for a in old if a not in new or a not in c.source.owners and repair.said(project, old[a]) != repair.said(again, new[a])]
    extra = [a for a in new if a not in old and "_quarantine" not in a]
    return f"the edit also changes {(moved + extra)[0]}" if moved or extra else ""


def lift(project, usage) -> list[Change]:
    """A quarantined identity that was refused since then is needed after all: take the block away."""
    changes = []
    for r in project.resources:
        if not re.fullmatch(r"aws_iam_(role|user)_policy", r["type"]) or r["values"].get("name") != NAME:
            continue
        kind = r["type"].split("_")[2]
        p = project.named(kind, r["values"].get(kind), r["module"])
        text, block = project.texts[r["file"]], r["block"]
        above = text[max(0, block.start - 400):block.start]
        since = re.findall(re.escape(MARK) + r".*? up to (\d{4}-\d\d-\d\d)", above)
        stopped = [*((who, a, w) for (who, a, _), w in usage.refused.items()), *((*k, w) for k, w in usage.barred.items())]
        calls = {(a, w) for who, a, w in stopped if p and who == p.arn and w[:10] > (since[-1] if since else "")}
        if not calls or any(c.file == r["file"] and c.edits[0].start == _cut_block(text, block).start for c in changes):
            continue
        names = sorted({a for a, _ in calls})
        held = [v for d in p.policies for st in d.statements for v in st.values]
        c = Change(f"Lift the quarantine of {p.address}", r["file"], r["line"], [p.arn], held, [s for s in held if s != DENY],
                   [_cut_block(text, block)], [], 0, kind="lift", source=_Source([r["address"]]),
                   proof={"proved": True, "reason": ""}, replayed=len(calls),
                   notes=[f"It was refused {', '.join(names[:6])} on {max(w for _, w in calls)[:10]}. "
                          "Everything it could do before works again."],
                   review=["make sure this was your own job. A stolen key trying doors looks the same in the logs"])
        changes.append(c)
    return changes
