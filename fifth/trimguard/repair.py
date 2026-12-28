"""Repair misconfigurations by writing the setting a rule names.

Which setting repairs which finding is data, in policies/repairs.rego and in the user's own --policy-dir. Nothing here
knows a single rule. Each repair is written to a copy, read back and judged again: the finding must be gone, nothing new
may appear, and nothing but the named settings may differ.
"""
from __future__ import annotations

import shutil
import tempfile
from collections import defaultdict
from pathlib import Path

from . import hcl, k8s, textfile
from .refine import Change, Edit, Skipped, _line_indent, apply_edits
from .tfmodel import Project, in_json

INSIDE = "container."


class CannotRepair(ValueError):
    pass


def wanted(findings, repairs: dict, chosen: list) -> list[dict]:
    """The findings to repair. `chosen` holds rule ids, or "all"."""
    unknown = set(chosen) - {"all"} - set(repairs)
    if unknown:
        raise ValueError(f"--fix does not know {', '.join(sorted(unknown))}. It can repair: {', '.join(sorted(repairs))}")
    return [f for f in findings if f["id"] in repairs and not f.get("fixed") and ("all" in chosen or f["id"] in chosen)]


def propose(project, cluster, findings, repairs, chosen) -> tuple[list[Change], list[Skipped]]:
    """One change for each place in the code, however many findings and copies it repairs."""
    rows = {r["address"]: r for r in project.resources} if project else {}
    objects = {(o.title, o.file, o.line): o for o in cluster.objects} if cluster else {}
    places = defaultdict(list)
    for f in wanted(findings, repairs, chosen):
        row, obj = rows.get(f["target"]), objects.get((f["target"], f["file"], f["line"]))
        if row:
            places["tf", row["block"].file, row["block"].start].append((f, row))
        elif obj:
            places["k8s", obj.file, obj.node.start_mark.index].append((f, obj))
    changes, skipped = [], []
    for (kind, file, _), found in places.items():
        thing = found[0][1]
        cloud = found[0][0]["cloud"]
        settings, risks, titles = {}, [], []
        for f, _ in found:
            fix = repairs[f["id"]]
            for path, value in fix["set"].items():
                if isinstance(value, dict):
                    raise ValueError(f"the repair for {f['id']} sets {path} to an object. Name each setting in it with dots")
                where = (f["part"], *path.removeprefix(INSIDE).split(".")) if path.startswith(INSIDE) else ("", *path.split("."))
                settings[where] = value
            risks.append(fix.get("risk", ""))
            titles.append(f["title"])
        targets = sorted({f["target"] for f, _ in found})
        name = "Repair " + targets[0] + (f" and {len(targets) - 1} more" if len(targets) > 1 else "")
        try:
            edits = _terraform(project, thing, settings) if kind == "tf" else _yaml(cluster, thing, settings)
        except CannotRepair as err:
            skipped.append(Skipped(name, f"{'; '.join(dict.fromkeys(titles))}. {err}", cloud=cloud))
            continue
        change = Change(name, file, found[0][0]["line"], [], [], [], edits, [], 0, kind="harden", cloud=cloud,
                        proof={"proved": True, "reason": ""}, source=_Source(targets, settings, [f for f, _ in found],
                                       cluster.objects.index(thing) if kind == "k8s" else 0),
                        review=[f"{r}. The logs cannot rule that out" for r in dict.fromkeys(risks) if r],
                        notes=[f"Repairs: {t}." for t in dict.fromkeys(titles)])
        changes.append(change)
    return changes, skipped


class _Source:
    """What a repair is about."""
    kind = "repair"

    def __init__(self, targets, settings, findings, index):
        self.owners, self.settings, self.findings, self.index = targets, settings, findings, index

    @property
    def keys(self) -> set:
        return {path[1] for path in self.settings}


# ---- Terraform -------------------------------------------------------------------
def _literal(value) -> str:
    if isinstance(value, bool) or value is None:
        return {True: "true", False: "false", None: "null"}[value]
    if isinstance(value, list):
        return "[" + ", ".join(map(_literal, value)) + "]"
    return hcl.quote(value) if isinstance(value, str) else str(value)


def _tree(settings: dict) -> dict:
    out: dict = {}
    for path, value in settings.items():
        here = out
        for p in path[:-1]:
            here = here.setdefault(p, {})
        here[path[-1]] = value
    return out


def _terraform(project, row, settings) -> list[Edit]:
    if in_json(row["file"]):
        raise CannotRepair("It is written in Terraform's JSON form, so change it by hand")
    return _in_block(project.texts[row["file"]], row["block"], _tree({p[1:]: v for p, v in settings.items()}))


def _in_block(text: str, block, tree: dict) -> list[Edit]:
    edits, attrs, blocks = [], [], []
    pad = _line_indent(text, block.start)
    for key, value in tree.items():
        if isinstance(value, dict):
            inside = block.children(key)
            if key in block.attrs or any(b.labels[:1] == [key] for b in block.children("dynamic")) or len(inside) > 1:
                raise CannotRepair(f"{key} is generated or written more than once, so change it by hand")
            if inside:
                edits += _in_block(text, inside[0], value)
            else:
                blocks += _written(key, value, pad + "  ")
        elif key in block.attrs:
            old = block.attrs[key].expr
            if old.kind not in ("lit", "tup"):
                raise CannotRepair(f"{key} is set by {' '.join(text[old.start:old.end].split())[:80]}, so change it there")
            edits.append(Edit(block.file, old.start, old.end, _literal(value)))
        else:
            attrs.append(f"{pad}  {key} = {_literal(value)}")
    if not attrs and not blocks:
        return edits
    close = block.end - 1
    line = text.rfind("\n", 0, close) + 1
    if line <= block.start or text[line:close].strip():
        if block.attrs or block.blocks:
            raise CannotRepair("the block is written on one line, so change it by hand")
        return [Edit(block.file, close, close, "\n" + "\n".join(attrs + blocks) + f"\n{pad}")]
    after = max((a.end for a in block.attrs.values()), default=None)
    if attrs and after is not None:
        spot = text.index("\n", after) + 1
        edits.append(Edit(block.file, spot, spot, "\n".join(attrs) + "\n"))
        attrs = []
    if attrs or blocks:
        edits.append(Edit(block.file, line, line, "\n".join(attrs + blocks) + "\n"))
    return edits


def _written(key: str, tree: dict, pad: str) -> list[str]:
    out = [f"{pad}{key} {{"]
    for k, v in tree.items():
        out += _written(k, v, pad + "  ") if isinstance(v, dict) else [f"{pad}  {k} = {_literal(v)}"]
    return [*out, pad + "}"]


# ---- Kubernetes --------------------------------------------------------------------
_POD = {"Pod": ("spec",), "CronJob": ("spec", "jobTemplate", "spec", "template", "spec")}


def _yaml(cluster, obj, settings) -> list[Edit]:
    text, edits = cluster.texts[obj.file], []
    pod = obj.node
    for key in _POD.get(obj.kind, ("spec", "template", "spec")):
        pod = _child(pod, key)
    by_part = defaultdict(dict)
    for path, value in settings.items():
        by_part[path[0]][path[1:]] = value
    for part, some in by_part.items():
        for node in [pod] if not part else [c for name in ("containers", "initContainers") for c in _items(_child(pod, name))
                                            if _scalar(_child(c, "name")) == part]:
            edits += _in_mapping(text, obj.file, node, _tree(some))
    return list(dict.fromkeys(edits))  # two containers can share their settings through a YAML anchor


def _child(node, key):
    return next((v for k, v in node.value if k.value == key), None) if node is not None and node.id == "mapping" else None


def _items(node):
    return node.value if node is not None and node.id == "sequence" else []


def _scalar(node):
    return node.value if node is not None and node.id == "scalar" else None


def _in_mapping(text: str, file: str, node, tree: dict) -> list[Edit]:
    if node is None or node.id != "mapping" or node.flow_style or not node.value:
        raise CannotRepair("the settings are written on one line, so change them by hand")
    edits, new = [], []
    start = node.value[0][0].start_mark  # the mark of the mapping itself can be that of its anchor
    pad = " " * start.column
    for key, value in tree.items():
        old = _child(node, key)
        if isinstance(value, dict) and old is not None and old.id == "mapping" and old.value:
            edits += _in_mapping(text, file, old, value)
        elif old is None:
            new += _yaml_lines(key, value, pad)
        elif isinstance(value, dict) or old.id != "scalar" or old.start_mark.index == old.end_mark.index:
            raise CannotRepair(f"{key} is not written as a plain setting, so change it by hand")
        else:
            edits.append(Edit(file, old.start_mark.index, old.end_mark.index, _yaml_value(value)))
    if new:
        # After an entry that fits on its line. In front of the first one when there is none.
        for k, v in node.value:
            end = text.find("\n", v.end_mark.index) if v.id == "scalar" and v.style not in ("|", ">") else -1
            if v.id == "scalar" and v.style not in ("|", ">") and k.start_mark.line == v.end_mark.line:
                spot = end if end >= 0 else len(text)
                spot -= text[spot - 1:spot] == "\r"
                return [*edits, Edit(file, spot, spot, "\n" + "\n".join(new))]
        edits.append(Edit(file, start.index, start.index, "\n".join(new).lstrip() + "\n" + pad))
    return edits


def _yaml_value(value) -> str:
    return _literal(value)


def _yaml_lines(key, value, pad) -> list[str]:
    if not isinstance(value, dict):
        return [f"{pad}{key}: {_yaml_value(value)}"]
    return [f"{pad}{key}:"] + [x for k, v in value.items() for x in _yaml_lines(k, v, pad + "  ")]


# ---- judging the result ------------------------------------------------------------
def verify(changes, before, project, cluster, state, judge):
    """Write all repairs to a copy, read it back and look for misconfigurations again. `judge` finds them."""
    old = {_key(f) for f in before}
    check = lambda some: _check(some, old, project, cluster, state, judge)
    live = [c for c in changes if not c.blocked]
    if live and any(check(live)):
        for c in live:  # one bad edit can spoil the file for the others, so ask again one at a time
            c.blocked = check([c])[0]
        live = [c for c in live if not c.blocked]
        for c, why in zip(live, check(live) if live else []):
            c.blocked = why


def _key(f: dict) -> tuple:
    return f["id"], f["target"], f.get("part")


def _check(changes, old: set, project, cluster, state, judge) -> list[str]:
    """For each change, why it must not be made, or nothing."""
    texts = {**(project.texts if project else {}), **(cluster.texts if cluster else {})}
    new = apply_edits(texts, [e for c in changes for e in c.edits])
    with tempfile.TemporaryDirectory() as tmp:
        try:
            code = _reread(project, new, Path(tmp) / "tf", lambda p: Project(p, state, project.account, project.region,
                                                                              project.gcp_project)) if project else None
            pods = _reread(cluster, new, Path(tmp) / "k8s", k8s.Cluster) if cluster else None
        except (ValueError, OSError) as err:
            return [f"the repaired files could not be read back: {err}"] * len(changes)
        after = {_key(f): f for f in judge(code, pods)}
    out = []
    for c in changes:
        fresh = [f for k, f in after.items() if k not in old and f["target"] in c.source.owners]
        if why := _differs(c.source, project, code, cluster, pods):
            out.append(why)
        elif {_key(f) for f in c.source.findings} & set(after):
            out.append("the misconfiguration is still there with this setting, so another setting causes it too")
        else:
            out.append(f"it would bring a new one: {fresh[0]['title']}" if fresh else "")
    return out


def _reread(source, new, tmp: Path, read):
    top = source.root
    while not all(Path(f).is_relative_to(top) for f in source.texts):
        top = top.parent
    shutil.copytree(top, tmp, ignore=shutil.ignore_patterns(".terraform", ".git", "*.tfstate*", "*.zip"))
    for f in source.texts:
        if f in new:
            textfile.write(tmp / Path(f).relative_to(top), new[f])
    return read(tmp / source.root.relative_to(top))


def said(project, value) -> str:
    """A value as text, whichever folder the code was read from."""
    return str(value).replace(str(project.root), "")


def _differs(source, project, code, cluster, pods) -> str:
    """Why the edit is not exactly what was meant, or nothing."""
    for target in source.owners:
        old = next((r for r in project.resources if r["address"] == target), None) if project else None
        if old:
            now = next((r["values"] for r in code.resources if r["address"] == target), {})
            extra = {k for k in {*old["values"], *now} if said(project, old["values"].get(k)) != said(code, now.get(k))} - source.keys
            if extra:
                return f"the edit also changes {', '.join(sorted(extra))}"
            continue
        was = cluster.objects[source.index]
        now = pods.objects[source.index] if len(pods.objects) == len(cluster.objects) else None
        meant = _unshared(was.raw)
        spec = k8s.pod_spec(k8s.Obj(was.kind, was.name, was.namespace, meant, "", None, 0))
        for (part, *path), value in source.settings.items():
            for here in [spec] if not part else [c for key in ("containers", "initContainers") for c in spec.get(key) or []
                                                 if c.get("name") == part]:
                for p in path[:-1]:
                    here = here.setdefault(p, {})
                here[path[-1]] = value
        if now is None or now.raw != meant:
            return "the edited file does not say what was planned"
    return ""


def _unshared(value):
    """A copy in which a YAML anchor and its uses are separate, so an edit that reaches both is noticed."""
    if isinstance(value, dict):
        return {k: _unshared(v) for k, v in value.items()}
    return [_unshared(v) for v in value] if isinstance(value, list) else value
