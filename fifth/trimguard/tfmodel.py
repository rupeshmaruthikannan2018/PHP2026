"""Turn a Terraform folder into principals, policy documents and resources.

Works from the source alone. When a `terraform show -json` file is supplied, its real
names and ARNs are used wherever the source cannot tell.
"""
from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import catalog, functions, hcl, textfile
from .hcl import Block, Node
from .iam import Principal, Statement, as_list, parse_policy, parse_statement

POLICY_LIMITS = {"aws_iam_policy": 6144, "aws_iam_role_policy": 10240, "aws_iam_user_policy": 2048,
                 "aws_iam_group_policy": 5120, "inline_policy": 10240}


class Unknown:
    """A value the source alone does not settle."""

    def __init__(self, text: str):
        self.text = re.sub(r"[{}\s]+", " ", text).strip()

    def __str__(self):
        return "${tf:" + self.text + "}"

    __repr__ = __str__


class Fails(Unknown):
    """Terraform certainly stops at this value, so try() goes on to the next one. Of an Unknown that cannot be said."""


class Partial(dict):
    """A resource, of which not every attribute is known. A missing one does exist in Terraform."""


ENDINGS = (".tf", ".tofu", ".tf.json", ".tofu.json")


def code_files(folder: Path) -> list[Path]:
    """The files Terraform or OpenTofu reads there. OpenTofu takes main.tofu instead of a main.tf beside it."""
    files = sorted(f for f in folder.iterdir() if f.name.endswith(ENDINGS) and f.is_file()) if folder.is_dir() else []
    names = {f.name for f in files}
    return [f for f in files if f.name.replace(".tf", ".tofu") == f.name or f.name.replace(".tf", ".tofu") not in names]


def plain(address: str) -> str:
    """An address without the name of the copy of the code it is in: "(prod).aws_iam_role.x" as "aws_iam_role.x"."""
    return re.sub(r"^\([^)]*\)\.?", "", address)


def several(addresses) -> str:
    """`a and 2 more`, where the same thing in another copy of the code is not one more."""
    names = list(dict.fromkeys(map(plain, addresses)))
    return names[0] + (f" and {len(names) - 1} more" if len(names) > 1 else "")


def in_json(file: str) -> bool:
    return str(file).endswith((".tf.json", ".tofu.json"))


def is_unknown(value) -> bool:
    return isinstance(value, Unknown) or (isinstance(value, str) and "${tf:" in value)


def _unsettled(value) -> bool:
    """True when any part of a value is unknown."""
    if isinstance(value, dict):
        return any(_unsettled(x) for kv in value.items() for x in kv)
    return any(map(_unsettled, value)) if isinstance(value, list) else is_unknown(value)


# These pass an unknown part through, so the parts that are known still count.
_PASSES = {"concat", "flatten", "merge", "keys", "values", "tolist", "tomap", "toset", "distinct", "jsonencode", "join",
           "format", "lookup", "sensitive", "nonsensitive", "coalesce", "formatlist", "compact", "zipmap", "element", "slice"}
# A list written with these is still a list of plain entries, which can be edited in place.
_PLAIN_CALLS = {"concat", "tolist", "toset", "distinct", "sort", "flatten", "jsonencode", "format", "join", "lower", "upper",
                "replace", "tostring", "file", "merge", "lookup", "try", "split", "tomap"}


def computed(node) -> bool:
    """True for a loop, a condition or a function result, which has no text of its own to edit."""
    if node.kind == "raw" or node.kind == "call" and node.value not in _PLAIN_CALLS:
        return True
    parts = [y for x in node.items for y in (x if isinstance(x, tuple) else (x,)) if isinstance(y, Node)]
    return any(map(computed, parts))


@dataclass
class Scope:
    module: "Module"
    each: tuple | None = None  # (key, value)
    count: int | None = None
    names: dict = field(default_factory=dict)  # what `for`, a dynamic block or a template file calls its values

    def naming(self, **names) -> "Scope":
        return replace(self, names={**self.names, **names})


@dataclass(eq=False)
class SrcStatement:
    """One statement as written in a file, with its value in every module instance."""
    file: str
    start: int
    end: int
    kind: str  # "obj" (jsonencode), "block" (policy document), "json" (JSON text)
    node: object = None  # Node, Block or raw dict
    values: list = field(default_factory=list)  # list[Statement]
    raw_resources: dict = field(default_factory=dict)  # value -> source text
    hold: str = ""
    index: int = 0
    trust: dict = field(default_factory=dict)  # raw statement, with Principal
    whole: list = field(default_factory=list)  # the raw statement of every instance


@dataclass(eq=False)
class Document:
    """A policy document: where it is written, and who it applies to."""
    key: tuple
    file: str
    kind: str
    module: "Module"
    statements: list
    span: tuple = ()
    container: object = None
    owners: dict = field(default_factory=dict)  # Terraform address -> resource type
    principals: set = field(default_factory=set)  # ARNs
    hold: str = ""
    homes: list = field(default_factory=list)  # the module of each instance, in the order of the statements' values

    strangers: bool = False  # it also applies to an identity that is not in this code
    copies: dict = field(default_factory=dict)  # ARN of an identity -> which instances it holds

    def __post_init__(self):
        self.homes = self.homes or [self.module]

    def rows(self) -> list[list]:
        """The statements of each instance."""
        count = max((len(s.values) for s in self.statements), default=0)
        return [[s.values[min(i, len(s.values) - 1)] for s in self.statements if s.values] for i in range(count)]

    def of(self, arn: str) -> list[list]:
        """The statements of the instances this identity holds. One code can say something else in every module or place."""
        rows = self.rows()
        mine = self.copies.get(arn)
        return [r for i, r in enumerate(rows) if i in mine] if mine and len(rows) == len(self.homes) else rows

    @property
    def limit(self) -> int:
        return min((POLICY_LIMITS.get(t, 6144) for t in self.owners.values()), default=6144)

    @property
    def name(self) -> str:
        return ", ".join(sorted(set(map(plain, self.owners)))) or self.file


@dataclass
class ManagedAttachment:
    """An AWS managed policy attached to a principal."""
    policy_arn: str
    principal: str
    address: str
    block: Block
    module: "Module"
    editable: bool
    target_text: str = ""

    @property
    def owners(self) -> dict:
        return {self.address: self.block.labels[0]}


class Module:
    def __init__(self, project, path: Path, address: str, inputs: dict, parent: Scope | None, env=None):
        self.project, self.path, self.address, self.inputs, self.parent = project, path, address, inputs, parent
        self.resources, self.datas, self.locals, self.variables = {}, {}, {}, {}
        self.outputs, self.calls, self.providers, self.children = {}, {}, [], {}
        self.tfvars: dict = {}
        self.top: Module = parent.module.top if parent else self  # the root module of this copy, see envs.py
        self._busy: set = set()
        changed = {}  # what override files change -> which file
        for f in code_files(path):
            root = project.parse(f)
            stem = f.name.split(".")[0]
            if stem == "override" or stem.endswith("_override"):
                changed.update({tuple(b.labels): f.name for b in root.blocks if b.type == "resource"})
                continue
            for b in root.blocks:
                if b.type == "resource" and len(b.labels) == 2:
                    self.resources[tuple(b.labels)] = b
                elif b.type == "data" and len(b.labels) == 2:
                    self.datas[tuple(b.labels)] = b
                elif b.type == "locals":
                    self.locals.update({k: a.expr for k, a in b.attrs.items()})
                elif b.type == "variable" and b.labels:
                    self.variables[b.labels[0]] = b
                elif b.type == "output" and b.labels:
                    self.outputs[b.labels[0]] = b
                elif b.type == "module" and b.labels:
                    self.calls[b.labels[0]] = b
                elif b.type == "provider":
                    self.providers.append(b)
        for labels, name in changed.items():
            if self.resources.pop(labels, None):
                project.notes.append(f"{address}{'.' if address else ''}{'.'.join(labels)}: {name} changes it, so it is "
                                     "left alone")
        if parent is None:
            self.account, self.region, self.gcp_project = env.account or project.account, project.region, \
                env.gcp_project or project.gcp_project
            self.workspace, self.provider_place = env.workspace, {}
            auto = sorted([*path.glob("*.auto.tfvars"), *path.glob("*.auto.tfvars.json")])
            for f in [path / "terraform.tfvars", path / "terraform.tfvars.json", *auto, *map(Path, env.files)]:
                if f.exists():
                    self.tfvars.update(self.read_values(f))
            self._settle(env)

    def read_values(self, file: Path) -> dict:
        """The expressions in a variable file."""
        return {k: a.expr for k, a in self.project.parse(file).attrs.items()}

    def _settle(self, env):
        """Where this copy of the code works, as far as its own providers say."""
        p = self.project
        for b in self.providers:
            for kind, key, given in (("aws", "region", p.given[1]), ("google", "project", env.gcp_project or p.given[2])):
                if not given and b.labels[:1] == [kind] and key in b.attrs and "alias" not in b.attrs:
                    v = self.eval(b.attrs[key].expr, Scope(self))
                    if isinstance(v, str) and not is_unknown(v):
                        setattr(self, "region" if kind == "aws" else "gcp_project", v)
        # Where each provider block works: {("google", alias or ""): project, ("azurerm", ...): subscription}
        for b in self.providers:
            key = {"google": "project", "google-beta": "project", "azurerm": "subscription_id"}.get(next(iter(b.labels), ""))
            alias = b.attrs.get("alias")
            if key and key in b.attrs:
                v = self.eval(b.attrs[key].expr, Scope(self))
                name = self.eval(alias.expr, Scope(self)) if alias else ""
                self.provider_place[b.labels[0], name] = v if isinstance(v, str) and not is_unknown(v) else ""

    # ---- evaluation -------------------------------------------------------
    def text(self, node: Node, file: str | None = None) -> str:
        for f in ([file] if file else self.files()):
            src = self.project.texts[f]
            if node.end <= len(src):
                return src[node.start:node.end]
        return "?"

    def files(self) -> list[str]:
        return [f for f in self.project.texts if Path(f).parent == self.path]

    def eval(self, node, scope: Scope):
        if node is None:
            return None
        k = node.kind
        if k == "lit":
            return node.value
        if k == "tmpl":
            out = []
            for p in node.items:
                v = p if isinstance(p, str) else Unknown("directive") if p is None else self.eval(p, scope)
                if isinstance(v, (bool, float)):
                    v = functions.text(v)
                if isinstance(v, (list, dict)):
                    v = Unknown("value")
                out.append("" if v is None else str(v))
            if len(out) == 1 and not isinstance(node.items[0], str):
                return self.eval(node.items[0], scope) if node.items[0] is not None else Unknown("directive")
            return "".join(out)
        if k == "tup":
            return [self.eval(n, scope) for n in node.items]
        if k == "obj":
            return {str(self.eval(a, scope)): self.eval(b, scope) for a, b in node.items}
        if k == "ref":
            return scope.names.get(node.value, Unknown(str(node.value)))
        if k == "raw":
            return self._raw(node, scope)
        if k == "call":
            return self._call(node, scope)
        if k == "path":
            return self._path(node, scope)
        return Unknown("expression")

    def _raw(self, node: Node, scope: Scope):
        """Operators, conditions and loops."""
        def known(n):
            v = self.eval(n, scope)
            if _unsettled(v):
                raise ValueError("unknown")
            return v

        form = node.value[0] if node.value else ""
        try:
            if form == "group":
                return self.eval(node.items[0], scope)
            if form == "ops":
                return functions.operate(node.value[1], known, lambda n: self.eval(n, scope))
            if form == "unary":
                return functions.unary(node.value[1], known(node.items[0]))
            if form == "for":
                return self._loop(node, scope)
        except (ValueError, TypeError, ArithmeticError, IndexError, KeyError):
            pass
        return Unknown(form or "expression")

    def _loop(self, node: Node, scope: Scope):
        _, names, keyed, tested, grouped = node.value
        source = self.eval(node.items[0], scope)
        if isinstance(source, Unknown) or source is None:
            return Unknown("for")
        rows = functions.rows(source if isinstance(source, (dict, list)) else [source])
        out = {} if keyed else []
        for k, v in rows:
            here = scope.naming(**dict(zip(names, (k, v)) if len(names) == 2 else [(names[0], v)]))
            if tested:
                keep = self.eval(node.items[-1], here)
                if _unsettled(keep):
                    return Unknown("for")
                if not functions.truth(keep):
                    continue
            if not keyed:
                out.append(self.eval(node.items[1], here))
                continue
            name = self.eval(node.items[1], here)
            if isinstance(name, (Unknown, list, dict)) or name is None:
                return Unknown("for")
            value = self.eval(node.items[2], here)
            if grouped:
                out.setdefault(str(name), []).append(value)
            else:
                out[str(name)] = value
        return out

    def _call(self, node: Node, scope: Scope):
        name = node.value.removeprefix("core::")
        if name in ("try", "can"):
            for a in node.items:
                v = self.eval(a, scope)
                if name == "can":
                    return False if isinstance(v, Fails) else Unknown("can()") if _unsettled(v) else True
                if not isinstance(v, Fails):  # one that cannot be told may well be the answer, so the next one is no guess
                    return v
            return Fails(f"{name}()")
        args = []
        for a in node.items:
            spread = a.kind == "raw" and a.value == ("spread",)
            v = self.eval(a.items[0] if spread else a, scope)
            args += v if spread and isinstance(v, list) else [v]
        partly = any(isinstance(a, Unknown) for a in args) if name in _PASSES else any(map(_unsettled, args))
        if any(isinstance(a, Fails) for a in args):
            return Fails(f"{name}()")
        try:
            if name == "concat":
                return [x for a in args for x in as_list(a)]
            if partly:
                return Unknown(f"{name}()")
            if name == "jsonencode":
                out = json.dumps(args[0], default=str, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                return out.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
            if name == "file":
                return textfile.read(self._beside(args[0]))
            if name == "templatefile":
                path = self._beside(args[0])
                return self.eval(hcl.template(textfile.read(path), str(path)), Scope(self, names=dict(args[1])))
            if name == "abspath":
                return args[0]
            if name == "lookup":
                return args[0].get(args[1], args[2] if len(args) > 2 else Unknown("lookup()"))
            if name == "join":
                return args[0].join(str(x) for x in args[1])
            if name in functions.FUNCTIONS:
                return functions.FUNCTIONS[name](*args)
        except (TypeError, KeyError, IndexError, AttributeError, OSError, StopIteration, ValueError, ArithmeticError,
                re.error, functions.yaml.YAMLError):
            pass
        return Unknown(f"{name}()")

    def _beside(self, name: str) -> Path:
        """Terraform reads a relative path from the folder it runs in."""
        path = Path(name)
        return path if path.is_absolute() else next((p for p in (self.project.root / path, self.path / path) if p.exists()), path)

    def _walk(self, value, steps, scope):
        for i, (kind, s) in enumerate(steps):
            key = s if kind == "attr" else self.eval(s, scope)
            if key == "*" and not isinstance(value, Unknown):
                rows = value if isinstance(value, list) else [] if value is None else [value]
                return [self._walk(v, steps[i + 1:], scope) for v in rows]
            if isinstance(value, Unknown) or isinstance(key, Unknown):
                return value if isinstance(value, Fails) else Unknown("value")
            if value is None or isinstance(value, str):
                return Unknown("value") if is_unknown(value) else Fails("value")
            if isinstance(value, dict):
                sure = not isinstance(value, Partial) and not any(map(is_unknown, value))
                value = value.get(str(key), (Fails if sure else Unknown)(f"no key {key}"))
            elif isinstance(value, list) and str(key).isdigit() and int(key) < len(value):
                value = value[int(key)]
            else:
                return Unknown("value") if _unsettled(value) else Fails("value")
        return value

    def _path(self, node: Node, scope: Scope):
        base, steps = node.value, node.items
        if base.kind != "ref":
            return self._walk(self.eval(base, scope), steps, scope)
        head = base.value
        if head in scope.names:
            return self._walk(scope.names[head], steps, scope)
        names = [s if k == "attr" else None for k, s in steps]
        label = ".".join([head, *[n if n is not None else "[...]" for n in names]])
        guard = (id(node), scope.each[0] if scope.each else None, scope.count)
        if guard in self._busy or not names or names[0] is None:
            return Unknown(label)
        self._busy.add(guard)
        try:
            if head == "var":
                target, tscope = self.variable(names[0])
                value = tscope.module.eval(target, tscope) if target is not None else Unknown(label)
                kind = self.variables[names[0]].attrs.get("type") if names[0] in self.variables else None
                if kind is not None and target is not None:
                    value = self._typed(kind.expr, value)
                return self._walk(value, steps[1:], scope) if len(steps) > 1 else value
            if head == "local" and names[0] in self.locals:
                return self._walk(self.eval(self.locals[names[0]], Scope(self)), steps[1:], scope) \
                    if len(steps) > 1 else self.eval(self.locals[names[0]], Scope(self))
            if head == "each" and scope.each:
                return self._walk(scope.each[0] if names[0] == "key" else scope.each[1], steps[1:], scope)
            if head == "count" and scope.count is not None:
                return scope.count
            if head == "terraform" and names[0] == "workspace" and self.top.workspace:
                return self.top.workspace
            if head == "path":
                return str(self.path if names[0] == "module" else self.project.root)
            if head == "module" and names[0] in self.children:
                kids, steps = self.children[names[0]], steps[1:]
                if steps and steps[0][0] == "index":
                    key = self.eval(steps[0][1], scope)
                    if key != "*":
                        tail = f"[{json.dumps(key)}]" if not isinstance(key, Unknown) else "?"
                        kids = [k for k in kids if k.address.endswith(tail)]
                    steps = steps[1:]
                    if key == "*" and steps:
                        return [self._walk(k.output(steps[0][1]), steps[1:], scope) for k in kids]
                if len(kids) == 1 and steps and steps[0][0] == "attr":
                    return self._walk(kids[0].output(steps[0][1]), steps[1:], scope)
                return Unknown(label)
            is_data = head == "data"
            if is_data:
                rtype, steps = names[0], steps[1:]
            else:
                rtype = head
            if not steps or steps[0][0] != "attr":
                return Unknown(label)
            name, rest, index = steps[0][1], steps[1:], None
            if not is_data and (rtype, name) in self.resources and (
                    not rest or rest[0][1] == "*" or rest[0][0] == "index" and self.eval(rest[0][1], scope) == "*"):
                return self._walk(self._whole(rtype, name), rest, scope)
            if not rest:
                return Unknown(label)
            if rest[0][0] == "index":
                index = self.eval(rest[0][1], scope)
                rest = rest[1:]
            if not rest or isinstance(index, Unknown) or rest[0][1] == "*":
                return Unknown(label)
            attr = rest[0][1]
            value = self.data_attr(rtype, name, attr) if is_data else self.resource_attr(rtype, name, index, attr)
            return self._walk(value, rest[1:], scope) if len(rest) > 1 else value
        finally:
            self._busy.discard(guard)

    def output(self, name: str):
        out = self.outputs.get(name)
        return self.eval(out.attrs["value"].expr, Scope(self)) if out and "value" in out.attrs else Unknown(f"output {name}")

    def _whole(self, rtype: str, name: str):
        """A resource used as a value: one object, a list with count, a map with for_each."""
        block, rows = self.resources[(rtype, name)], {}
        for index, scope in self.instances(block):
            state = self.project.state.get(self.full(f"{rtype}.{name}" + ("" if index is None else f"[{json.dumps(index)}]")))
            row = Partial({**(state or {}), **self.values(block, scope)})
            for attr in ("arn", "id", "name"):
                if attr not in row:
                    row[attr] = self.resource_attr(rtype, name, index, attr)
            rows[index] = row
        if "for_each" in block.attrs:
            return rows
        return list(rows.values()) if "count" in block.attrs else rows.get(None, Unknown(f"{rtype}.{name}"))

    def variable(self, name: str):
        """Follow a variable to the expression that sets it, in the scope that wrote it."""
        if name in self.inputs:
            return self.inputs[name], self.parent
        if name in self.tfvars:
            return self.tfvars[name], Scope(self)
        block = self.variables.get(name)
        default = block.attrs.get("default") if block else None
        return (default.expr if default else None), Scope(self)

    def _typed(self, kind: Node, value):
        """A value the way the declared type of its variable changes it: sets, defaults of optional parts, numbers as text."""
        if value is None or isinstance(value, Unknown):
            return value
        name, inside = kind.value, kind.items
        try:
            if kind.kind == "ref" and not is_unknown(value) and name in ("string", "number", "bool"):
                return functions.FUNCTIONS["to" + name](value)
            if kind.kind != "call" or not inside:
                return value
            if name in ("list", "set") and isinstance(value, list):
                out = [self._typed(inside[0], v) for v in value]
                return out if name == "list" else functions.Set(out) if _unsettled(out) else functions.as_set(out)
            if name == "map" and isinstance(value, dict):
                return {k: self._typed(inside[0], v) for k, v in value.items()}
            if name == "object" and isinstance(value, dict) and inside[0].kind == "obj":
                out = {}
                for key, part in inside[0].items:
                    maybe = part.kind == "call" and part.value == "optional"
                    given = value.get(key.value)
                    if given is None and maybe:
                        given = self.eval(part.items[1], Scope(self)) if len(part.items) > 1 else None
                    elif key.value not in value:
                        given = Unknown(str(key.value))
                    out[key.value] = self._typed(part.items[0] if maybe else part, given)
                return out
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            pass
        return value

    def full(self, addr: str) -> str:
        return f"{self.address}.{addr}" if self.address else addr

    def data_attr(self, rtype, name, attr):
        p, top = self.project, self.top
        known = {("aws_caller_identity", "account_id"): top.account, ("aws_partition", "partition"): "aws",
                 ("aws_partition", "dns_suffix"): "amazonaws.com", ("aws_region", "name"): top.region,
                 ("aws_region", "region"): top.region, ("aws_region", "id"): top.region,
                 ("google_project", "project_id"): top.gcp_project, ("google_client_config", "project"): top.gcp_project}
        if (rtype, attr) in known:
            return known[(rtype, attr)]
        block = self.datas.get((rtype, name))
        if rtype == "aws_iam_policy_document" and attr in ("json", "minified_json") and block and \
                not {"count", "for_each"} & set(block.attrs):
            doc = p._read("block", self, block, Scope(self), block.file)
            return json.dumps({"Version": "2012-10-17", "Statement": [t for st in doc.statements for t in st.whole]})
        state = p.state.get(self.full(f"data.{rtype}.{name}"))
        if state and state.get(attr) is not None and rtype != "aws_iam_policy_document":
            return state[attr]
        return Unknown(f"data.{rtype}.{name}.{attr}")

    def resource_attr(self, rtype, name, index, attr):
        block = self.resources.get((rtype, name))
        if block is None:
            return Unknown(f"{rtype}.{name}.{attr}")
        addr = f"{rtype}.{name}" + ("" if index is None else f"[{json.dumps(index)}]")
        state = self.project.state.get(self.full(addr))
        if state and state.get(attr) is not None and attr != "policy":
            return state[attr]
        scope = next((s for i, s in self.instances(block) if i == index), None)
        if scope is None:
            return Unknown(f"{addr}.{attr}")
        if attr in block.attrs:
            return self.eval(block.attrs[attr].expr, scope)
        return self._computed(rtype, addr, attr, block, scope)

    def _computed(self, rtype, addr, attr, block, scope):
        from . import azure, gcp  # they build on this module
        acct, region = self.top.account, self.top.region

        def own(key, default=None):
            if key in block.attrs:
                return self.eval(block.attrs[key].expr, scope)
            return default
        for prefix, cloud in (("google_", gcp), ("azurerm_", azure)):
            if rtype.startswith(prefix):
                value = cloud.computed(self, rtype, addr, attr, own)
                return Unknown(f"{addr}.{attr}") if value is None or is_unknown(value) and attr == "email" else value

        name_key = {"aws_s3_bucket": "bucket", "aws_lambda_function": "function_name"}.get(rtype, "name")
        name = own(name_key)
        if name is None or is_unknown(name):
            # Unique stand-in so that links between resources still resolve.
            name = str(Unknown(self.full(addr)))
        path = own("path", "/") or "/"
        shapes = {
            "aws_s3_bucket": f"arn:aws:s3:::{name}",
            "aws_dynamodb_table": f"arn:aws:dynamodb:{region}:{acct}:table/{name}",
            "aws_sqs_queue": f"arn:aws:sqs:{region}:{acct}:{name}",
            "aws_sns_topic": f"arn:aws:sns:{region}:{acct}:{name}",
            "aws_lambda_function": f"arn:aws:lambda:{region}:{acct}:function:{name}",
            "aws_cloudwatch_log_group": f"arn:aws:logs:{region}:{acct}:log-group:{name}",
            "aws_kinesis_stream": f"arn:aws:kinesis:{region}:{acct}:stream/{name}",
            "aws_ecr_repository": f"arn:aws:ecr:{region}:{acct}:repository/{name}",
            "aws_secretsmanager_secret": f"arn:aws:secretsmanager:{region}:{acct}:secret:{name}-??????",
            "aws_ssm_parameter": f"arn:aws:ssm:{region}:{acct}:parameter/{str(name).lstrip('/')}",
            "aws_iam_role": f"arn:aws:iam::{acct}:role{path}{name}",
            "aws_iam_user": f"arn:aws:iam::{acct}:user{path}{name}",
            "aws_iam_group": f"arn:aws:iam::{acct}:group{path}{name}",
            "aws_iam_policy": f"arn:aws:iam::{acct}:policy{path}{name}",
            "aws_iam_instance_profile": f"arn:aws:iam::{acct}:instance-profile{path}{name}",
        }
        if attr in ("arn", "qualified_arn") and rtype in shapes:
            return shapes[rtype]
        if attr == "id" and rtype in shapes:
            return shapes[rtype] if rtype in ("aws_iam_policy", "aws_sns_topic") else name
        if attr in ("name", "bucket", "function_name"):
            return name
        return Unknown(f"{addr}.{attr}")

    # ---- instances --------------------------------------------------------
    def instances(self, block: Block) -> list[tuple]:
        """[(index, scope)] after count and for_each."""
        base = Scope(self)
        if "for_each" in block.attrs:
            v = self.eval(block.attrs["for_each"].expr, base)
            if isinstance(v, dict):
                return [(k, Scope(self, each=(k, x))) for k, x in v.items()]
            if isinstance(v, list) and not any(is_unknown(x) for x in v):
                return [(k, Scope(self, each=(k, k))) for k in v]
            keys = self._state_indexes(block)
            return [(k, Scope(self, each=(k, Unknown("each.value")))) for k in keys]
        if "count" in block.attrs:
            v = self.eval(block.attrs["count"].expr, base)
            if isinstance(v, int) and not isinstance(v, bool):
                return [(i, Scope(self, count=i)) for i in range(v)]
            return [(i, Scope(self, count=i)) for i in self._state_indexes(block)]
        return [(None, base)]

    def _state_indexes(self, block: Block) -> list:
        head = self.full(".".join(block.labels)) + "["
        found = [json.loads(a[len(head):-1]) for a in self.project.state if a.startswith(head)]
        if not found:
            self.project.notes.append(f"{self.full('.'.join(block.labels))}: count or for_each depends on values "
                                      "not in the code; supply a state file to include it")
        return found

    def values(self, block: Block, scope: Scope) -> dict:
        out = {k: self.eval(a.expr, scope) for k, a in block.attrs.items()}
        for kind, b, here in self.nested(block, scope):
            if kind in block.attrs:
                continue  # the JSON form has blocks and settings in one place
            out.setdefault(kind, [])
            if isinstance(out[kind], list):
                out[kind].append(self.values(b, here))
        return out

    def nested(self, block: Block, scope: Scope, only: str = ""):
        """(type, block, scope) of the blocks inside, with every `dynamic` one written out."""
        for b in block.blocks:
            if b.type != "dynamic" or not b.labels:
                if only in ("", b.type):
                    yield b.type, b, scope
                continue
            each, content = b.attrs.get("for_each"), b.children("content")
            if only not in ("", b.labels[0]) or not each or not content:
                continue
            rows = self.eval(each.expr, scope)
            rows = functions.rows(rows) if isinstance(rows, (dict, list)) else [(Unknown("key"), Unknown("value"))]
            called = b.attrs.get("iterator")
            name = str(called.expr.value) if called else b.labels[0]
            for k, v in rows:
                yield b.labels[0], content[0], scope.naming(**{name: {"key": k, "value": v}})


class Project:
    def __init__(self, root: Path, state: dict | None = None, account: str = "", region: str = "",
                 gcp_project: str = "", env=None, others=()):
        """`env` says how the code is used, and `others` are more places where the same code runs. See envs.py."""
        from .envs import Env
        env, others = env or Env(), tuple(others)
        self.given = (account, region, gcp_project, env, others)
        self.root = Path(root).resolve()
        self.texts: dict[str, str] = {}
        self._parsed: dict[str, Block] = {}
        self.notes: list[str] = []
        self.state = _flatten_state(state or {})
        self.account = env.account or account or self._account_from_state() or "000000000000"
        self.region = region or "us-east-1"
        self.gcp_project = env.gcp_project or gcp_project or "unknown-project"
        self.main = Module(self, self.root, "", {}, None, env)
        self.region, self.gcp_project = self.main.region, self.main.gcp_project
        self.modules = [self.main]
        self._load_children(self.main, depth=0)
        for e in others:
            copy = Module(self, self.root, f"({e.label})", {}, None, e)
            self.modules.append(copy)
            self._load_children(copy, depth=0)
        self.principals: dict[str, Principal] = {}
        self.documents: dict[tuple, Document] = {}
        self.managed: list[ManagedAttachment] = []
        self.external: dict[str, list[str]] = defaultdict(list)
        self.resources: list[dict] = []
        self._collect()

    def parse(self, path: Path) -> Block:
        key = str(path)
        if key not in self._parsed:
            text = textfile.read(path)
            self.texts[key] = text
            try:
                self._parsed[key] = (hcl.parse_json if in_json(key) or key.endswith(".json") else hcl.parse)(text, key)
            except RecursionError:
                raise hcl.HclError(f"{key}: nested too deeply") from None
        return self._parsed[key]

    def _account_from_state(self) -> str:
        for v in self.state.values():
            m = re.match(r"arn:aws[\w-]*:[\w-]+:[\w-]*:(\d{12}):", str(v.get("arn") or ""))
            if m:
                return m.group(1)
        return ""

    def _load_children(self, module: Module, depth: int):
        for name, block in module.calls.items():
            src = block.attrs.get("source")
            value = module.eval(src.expr, Scope(module)) if src else None
            if not isinstance(value, str) or not value.startswith(("./", "../")):
                self.notes.append(f"{module.full('module.' + name)}: not a local folder, so its contents are not read")
                continue
            path = (module.path / value).resolve()
            if not path.is_dir() or depth > 8:
                self.notes.append(f"{module.full('module.' + name)}: folder {value} not found")
                continue
            inputs = {k: a.expr for k, a in block.attrs.items()}
            module.children[name] = []
            for index, scope in module.instances(block):
                addr = module.full(f"module.{name}") + ("" if index is None else f"[{json.dumps(index)}]")
                child = Module(self, path, addr, inputs, scope)
                module.children[name].append(child)
                self.modules.append(child)
                self._load_children(child, depth + 1)

    # ---- collecting -------------------------------------------------------
    def _each(self, *types):
        for m in self.modules:
            for (rtype, name), block in m.resources.items():
                if rtype in types:
                    for index, scope in m.instances(block):
                        yield m, block, scope, m.full(
                            f"{rtype}.{name}" + ("" if index is None else f"[{json.dumps(index)}]"))

    def _collect(self):
        for m in self.modules:
            for (rtype, name), block in m.resources.items():
                for index, scope in m.instances(block):
                    addr = f"{rtype}.{name}" + ("" if index is None else f"[{json.dumps(index)}]")
                    vals = m.values(block, scope)
                    vals = {**vals, **{k: v for k, v in (self.state.get(m.full(addr)) or {}).items()
                                       if k not in vals or is_unknown(vals[k])}}
                    if "arn" not in vals:
                        arn = m._computed(rtype, addr, "arn", block, scope)
                        if not isinstance(arn, Unknown):
                            vals["arn"] = arn
                    self.resources.append({
                        "address": m.full(addr), "type": rtype, "name": name, "values": vals, "file": block.file,
                        "line": self.texts[block.file].count("\n", 0, block.start) + 1, "block": block, "module": m, "scope": scope,
                        "single": index is None and "[" not in m.address})
        kinds = {"aws_iam_role": "role", "aws_iam_user": "user", "aws_iam_group": "group"}
        self.by_name, self._named = {}, {}  # a name is only unique within one copy of the code
        for r in self.resources:
            if r["type"] in kinds:
                v = r["values"]
                name = str(v.get("name") or v["arn"].rsplit("/", 1)[-1])
                p = Principal(v["arn"], kinds[r["type"]], r["address"], name, tags=v.get("tags") or {})
                if r["type"] == "aws_iam_role":
                    p.trust = self._trust(r)
                p = self.principals.setdefault(p.arn, p)
                self._named[r["module"].top, p.kind, name] = p
                self.by_name.setdefault((p.kind, name), p)
        policy_docs, self._instance = {}, {}  # ARN -> the document, and which instance of it
        for m, b, scope, addr in self._each("aws_iam_policy"):
            doc = self._document(m, b.attrs.get("policy"), scope, addr, "aws_iam_policy", b.file)
            arn = next(r["values"]["arn"] for r in self.resources if r["address"] == addr)
            policy_docs[arn] = doc
            self._instance[arn] = len(doc.homes) - 1
        self.policy_docs = policy_docs
        for kind in ("role", "user", "group"):
            rtype = f"aws_iam_{kind}_policy"
            for m, b, scope, addr in self._each(rtype):
                doc = self._document(m, b.attrs.get("policy"), scope, addr, rtype, b.file)
                self._attach(doc, kind, self._attr(m, b, scope, kind), addr, m)
            for m, b, scope, addr in self._each(f"{rtype}_attachment"):
                target = self._attr(m, b, scope, kind)
                self._attach_arn(policy_docs, self._attr(m, b, scope, "policy_arn"), kind, target, addr, b, m)
        for m, b, scope, addr in self._each("aws_iam_policy_attachment"):
            for kind in ("role", "user", "group"):
                for target in as_list(self._attr(m, b, scope, kind + "s")):
                    self._attach_arn(policy_docs, self._attr(m, b, scope, "policy_arn"), kind, target, addr, b, m,
                                     editable=False)
        for m, b, scope, addr in self._each("aws_iam_role"):
            role = self.resource(addr)["values"]
            for i, inline in enumerate(b.children("inline_policy")):
                doc = self._document(m, inline.attrs.get("policy"), scope, f"{addr}.inline_policy[{i}]",
                                     "inline_policy", b.file)
                self._attach(doc, "role", role["arn"], addr, m)
            # Only when the code sets it: in a state file it is a copy that can be older than the code.
            for arn in as_list(role.get("managed_policy_arns")) if "managed_policy_arns" in b.attrs else ():
                self._attach_arn(policy_docs, arn, "role", role["arn"], addr, b, m,
                                 editable=False)
        for _, _, _, addr in self._each("aws_iam_role", "aws_iam_user"):
            v = self.resource(addr)["values"]
            if v.get("permissions_boundary"):
                self.principals[v["arn"]].boundary = self._boundary(str(v["permissions_boundary"]), policy_docs)
        for m, b, scope, _ in self._each("aws_iam_user_group_membership", "aws_iam_group_membership"):
            many = "groups" in b.attrs
            users = as_list(self._attr(m, b, scope, "user" if many else "users"))
            groups = as_list(self._attr(m, b, scope, "groups" if many else "group"))
            for u in users:
                for g in groups:
                    user, group = self.named("user", u, m), self.named("group", g, m)
                    if user and group and group.arn not in user.groups:
                        user.groups.append(group.arn)

    def resource(self, address: str) -> dict:
        if not hasattr(self, "_by_address"):
            self._by_address = {r["address"]: r for r in self.resources}
        return self._by_address[address]

    @staticmethod
    def _attr(m, block, scope, name):
        a = block.attrs.get(name)
        return m.eval(a.expr, scope) if a else None

    def _trust(self, r) -> list[dict]:
        attr = r["block"].attrs.get("assume_role_policy")
        scope = next((s for i, s in r["module"].instances(r["block"])
                      if r["address"].endswith("" if i is None else f"[{json.dumps(i)}]")), Scope(r["module"]))
        if attr is None:
            return []
        doc = self._document(r["module"], attr, scope, r["address"], "trust", r["file"], keep=False)
        raw = []
        for s in doc.statements:
            raw.append(s.trust)
        return raw

    def _boundary(self, arn, docs):
        if arn in docs:
            return [s.values[-1] for s in docs[arn].statements if s.values]
        if arn in catalog.managed_policies():
            return parse_policy(catalog.managed_policies()[arn])
        return None

    def named(self, kind, target, module):
        """The identity code in this module means by a name or an ARN."""
        if target is None:
            return None
        name = str(target)
        return self._named.get((module.top, kind, name)) or self.principals.get(name)

    def again(self, folder: Path, state: dict | None) -> "Project":
        """The same reading of another copy of the files, such as the edited ones."""
        account, region, gcp_project, env, others = self.given

        def moved(e):
            return replace(e, files=tuple(str(Path(folder) / os.path.relpath(f, self.root)) for f in e.files))
        return Project(folder, state, account or self.account, region or self.region, gcp_project, moved(env), map(moved, others))

    def _attach(self, doc, kind, target, addr, module, instance=None):
        p = self.named(kind, target, module)
        if p is None:
            doc.strangers = True
            doc.hold = doc.hold or f"it is attached to a {kind} that is not in this code ({target})"
            self.notes.append(f"{addr}: {doc.hold}")
            return
        doc.principals.add(p.arn)
        doc.copies.setdefault(p.arn, set()).add(len(doc.homes) - 1 if instance is None else instance)
        if doc not in p.policies:
            p.policies.append(doc)

    def _attach_arn(self, docs, arn, kind, target, addr, block, module, editable=True):
        arn = str(arn)
        if arn in docs:
            self._attach(docs[arn], kind, target, addr, module, self._instance[arn])
            return
        p = self.named(kind, target, module)
        if arn in catalog.managed_policies():
            if p is None:
                self.notes.append(f"{addr}: the {kind} it is attached to is not in this code")
                return
            editable = editable and not in_json(block.file) and "for_each" not in block.attrs and "count" not in block.attrs \
                and "[" not in module.address and len({plain(x.address) for x in self.modules if x.path == module.path}) == 1
            a = block.attrs.get(kind)
            self.managed.append(ManagedAttachment(
                arn, p.arn, addr, block, module, editable,
                self.texts[block.file][a.expr.start:a.expr.end] if a else ""))
        elif p is not None:
            self.external[p.arn].append(arn)
            self.notes.append(f"{addr}: policy {arn} is not in this code, so its permissions are not analysed")

    def _document(self, m, attr, scope, addr, rtype, file, keep=True) -> Document:
        src = self._locate(m, attr.expr if attr else None, scope, file)
        if isinstance(src, str):
            doc = self._computed_document(m, attr.expr if attr else None, scope, addr, file, src)
            if not doc.statements:
                self.notes.append(f"{addr}: {doc.hold}")
        else:
            doc = self._read(*src)
            if in_json(doc.file) and doc.kind != "string":
                doc.key = (doc.file, id(src[2]))  # offsets inside a JSON string do not tell two policies apart
                doc.hold = doc.hold or "it is written in Terraform's JSON form, which this tool reads but does not edit"
        if keep:
            doc = self.documents.setdefault(doc.key, doc) if doc.key not in self.documents else \
                self._merge(self.documents[doc.key], doc)
            doc.owners[addr] = rtype
        return doc

    def _computed_document(self, m, node, scope, addr, file, why) -> Document:
        """A policy with no text of its own to edit. What it grants still counts, for the graph and for a person."""
        doc = Document((addr,), file, "none", m, [], (0, 0), hold=why)
        try:
            body = json.loads(m.eval(node, scope)) if node else None
            found = [parse_statement(s) for s in as_list(body["Statement"])] if isinstance(body, dict) else None
        except (ValueError, TypeError, KeyError, AttributeError):
            found = None
        if found is not None:
            doc.hold = "the policy is built by an expression, so there is no text of its own to edit. Change it by hand"
            for i, (raw, s) in enumerate(zip(as_list(body["Statement"]), found)):
                doc.statements.append(SrcStatement(file, 0, 0, "none", raw, [s], hold=doc.hold, index=i, trust=raw, whole=[raw]))
        return doc

    @staticmethod
    def _merge(old: Document, new: Document) -> Document:
        for a, b in zip(old.statements, new.statements):
            a.values += b.values
            a.whole += b.whole
            a.hold = a.hold or b.hold
            for k in list(a.raw_resources):  # the text must mean the same thing in every instance
                if k not in b.raw_resources:
                    a.raw_resources.pop(k)
        old.homes += new.homes
        if len(old.statements) != len(new.statements):
            old.hold = "it has a different number of statements in different instances"
        return old

    def _locate(self, m, node, scope, file):
        """Follow references to where the policy text really is."""
        for _ in range(12):
            if node is None:
                return "no policy text found"
            if node.kind == "call" and node.value == "jsonencode" and node.items:
                node = node.items[0]
                continue
            if node.kind == "tmpl" and node.value is None and len(node.items) == 1 and isinstance(node.items[0], Node):
                node = node.items[0]  # "${...}" around everything
                continue
            if node.kind == "obj":
                return ("obj", m, node, scope, self._file_of(m, node, file))
            if node.kind in ("lit", "tmpl"):
                return ("json", m, node, scope, self._file_of(m, node, file))
            if node.kind == "call" and node.value == "file":
                p = m.eval(node.items[0], scope)
                if isinstance(p, str) and not is_unknown(p):
                    path = Path(p) if Path(p).is_absolute() else m.path / p
                    if path.exists():
                        return ("jsonfile", m, path.resolve(), scope, str(path.resolve()))
                return "the policy file was not found"
            if node.kind == "path" and node.value.kind == "ref":
                head, steps = node.value.value, node.items
                names = [s[1] if s[0] == "attr" else None for s in steps]
                if head == "data" and names[0] == "aws_iam_policy_document" and names[-1] in ("json", "minified_json"):
                    block = m.datas.get(("aws_iam_policy_document", names[1]))
                    if block is None:
                        return "the policy document was not found"
                    if len(steps) == 4 and steps[2][0] == "index":
                        index = m.eval(steps[2][1], scope)
                        scope = next((s for i, s in m.instances(block) if i == index), None)
                        if scope is None:
                            return "the policy document instance could not be worked out"
                    elif len(steps) == 3:
                        scope = Scope(m)
                    return ("block", m, block, scope, block.file)
                if head == "local" and len(names) == 1 and names[0] in m.locals:
                    node, scope = m.locals[names[0]], Scope(m)
                    file = None
                    continue
                if head == "var" and len(names) == 1:
                    node, scope = m.variable(names[0])
                    m, file = scope.module, None
                    continue
                if head == "module" and names[0] in m.children and len(m.children[names[0]]) == 1 and len(names) == 2:
                    m = m.children[names[0]][0]
                    out = m.outputs.get(names[1])
                    if not out or "value" not in out.attrs:
                        return "the module output was not found"
                    node, scope, file = out.attrs["value"].expr, Scope(m), out.file
                    continue
            return "the policy is built by an expression this tool does not evaluate"
        return "the policy reference is too indirect"

    def _file_of(self, m, node, file):
        if file and self._contains(self._parsed[file], node):
            return file
        for f in m.files():
            if self._contains(self._parsed[f], node):
                return f
        return file

    def _contains(self, block, node) -> bool:
        """Whether an expression is written in this file. Each file is walked once, or a big one would be walked for every policy."""
        known = self.__dict__.setdefault("_nodes", {})
        if id(block) not in known:
            found, stack, blocks = set(), [], [block]
            while stack or blocks:
                if stack:
                    n = stack.pop()
                    found.add(id(n))
                    for x in n.items:
                        stack += [y for y in (x if isinstance(x, tuple) else (x,)) if isinstance(y, Node)]
                    if isinstance(n.value, Node):
                        stack.append(n.value)
                else:
                    b = blocks.pop()
                    stack += [a.expr for a in b.attrs.values()]
                    blocks += b.blocks
            known[id(block)] = block, found  # the block is kept, so that its id stays its own
        return id(node) in known[id(block)][1]

    # ---- reading statements -----------------------------------------------
    def _read(self, kind, m, src, scope, file) -> Document:
        if kind == "obj":
            doc = Document((file, src.start), file, kind, m, [], (src.start, src.end), src)
            body = next((v for k, v in src.items if k.value == "Statement"), None)
            nodes = [body] if body is not None and body.kind == "obj" else body.items \
                if body is not None and body.kind == "tup" else None
            if nodes is None:
                doc.hold = "its statement list is computed, not written out"
                self._add_computed(doc, m.eval(body, scope) if body is not None else None)
                return doc
            doc.container = body
            for i, n in enumerate(nodes):
                st = SrcStatement(file, n.start, n.end, "obj", n, index=i)
                if n.kind != "obj":
                    st.hold = "the statement is computed, not written out"
                    v = m.eval(n, scope)
                    st.values = [parse_statement(v) if isinstance(v, dict) and not _unsettled(v.get("Action"))
                                 else Statement("Allow", ("${tf:?}",), (), ("*",))]
                    st.whole = [v] if isinstance(v, dict) else []
                else:
                    fields = {str(k.value): v for k, v in n.items}
                    raw = {k: m.eval(v, scope) for k, v in fields.items()}
                    self._finish(st, raw, fields.get("Resource"), m, file, scope, [fields.get("Action"), fields.get("NotAction")])
                doc.statements.append(st)
            return doc
        if kind == "block":
            doc = Document((file, src.start), file, kind, m, [], (src.start, src.end), src)
            if any(k in src.attrs for k in ("source_policy_documents", "override_policy_documents",
                                            "source_json", "override_json")):
                doc.hold = "it merges other policy documents"
            if src.children("dynamic"):
                doc.hold = "it has dynamic statement blocks"
            if doc.hold:
                self._merged(doc, m, src, scope)
                return doc
            for i, b in enumerate(src.children("statement")):
                st = SrcStatement(file, b.start, b.end, "block", b, index=i)
                raw = self._statement(m, b, scope)
                if b.children("dynamic"):
                    st.hold = "it has dynamic blocks"
                res = b.attrs.get("resources")
                self._finish(st, raw, res.expr if res else None, m, file, scope,
                             [b.attrs[k].expr for k in ("actions", "not_actions") if k in b.attrs])
                doc.statements.append(st)
            return doc
        if kind == "json":
            heredoc = src.value if src.kind == "tmpl" else (src.items[0] if src.items else None)
            span = tuple(heredoc[1:]) if heredoc else (src.start, src.end)
            doc = Document((file, src.start), file, "heredoc" if heredoc else "string", m, [], span, src)
            evaluated = m.eval(src, scope)
            text = self.texts[file][span[0]:span[1]]
        else:
            doc = Document((file, 0), file, "jsonfile", m, [], None, src)
            text = evaluated = textfile.read(src)
            self.texts.setdefault(file, text)
            doc.span = (0, len(text))
        try:
            values = json.loads(evaluated) if isinstance(evaluated, str) else None
            raws = values if doc.kind == "string" else json.loads(text)
        except ValueError:
            values = raws = None
        if not isinstance(values, dict):
            doc.hold = "its JSON could not be read"
            return doc
        doc.container = raws
        for i, (v, r) in enumerate(zip(as_list(values.get("Statement")), as_list(raws.get("Statement")))):
            st = SrcStatement(file, doc.span[0], doc.span[1], "json", r, index=i)
            st.values.append(parse_statement(v))
            st.trust = v
            st.whole = [v]
            st.raw_resources = dict(zip(as_list(v.get("Resource")), as_list(r.get("Resource"))))
            doc.statements.append(st)
        if doc.kind == "string" and src.kind == "tmpl":
            doc.hold = "it is a quoted JSON string with references inside"
        return doc

    @staticmethod
    def _statement(m, b, scope) -> dict:
        """One statement block as AWS's JSON has it."""
        names = {"sid": "Sid", "effect": "Effect", "actions": "Action", "not_actions": "NotAction",
                 "resources": "Resource", "not_resources": "NotResource"}
        raw = {names[k]: m.eval(a.expr, scope) for k, a in b.attrs.items() if k in names}
        cond: dict = {}
        for _, c, here in m.nested(b, scope, "condition"):
            v = m.values(c, here)
            cond.setdefault(str(v.get("test")), {})[str(v.get("variable"))] = [_amp(x) for x in as_list(v.get("values"))]
        if cond:
            raw["Condition"] = cond
        princ: dict = {}
        for _, c, here in m.nested(b, scope, "principals"):
            v = m.values(c, here)
            princ.setdefault(str(v.get("type")), []).extend(as_list(v.get("identifiers")))
        if princ:
            raw["Principal"] = princ
        return raw

    def _merged(self, doc, m, src, scope):
        """What a document with merged or generated statements grants. Later ones replace those with the same id."""
        def texts(key):
            return [s for k in key if k in src.attrs for s in as_list(m.eval(src.attrs[k].expr, scope))]
        found: list = []

        def add(raws, override):
            for raw in raws:
                same = [i for i, x in enumerate(found) if override and raw.get("Sid") and x.get("Sid") == raw["Sid"]]
                if same:
                    found[same[0]] = raw
                else:
                    found.append(raw)
        try:
            for t in texts(("source_json", "source_policy_documents")):
                add(as_list(json.loads(t)["Statement"]), False)
            add([{"Effect": "Allow", **self._statement(m, b, here)} for _, b, here in m.nested(src, scope, "statement")], True)
            for t in texts(("override_json", "override_policy_documents")):
                add(as_list(json.loads(t)["Statement"]), True)
        except (ValueError, TypeError, KeyError, AttributeError):
            self.notes.append(f"{'.'.join(src.labels)}: part of what it merges is only known to Terraform, so it is not counted")
        self._add_computed(doc, found)

    @staticmethod
    def _add_computed(doc, raws):
        for i, raw in enumerate(raws if isinstance(raws, list) else []):
            if not isinstance(raw, dict):
                continue
            clean = {k: [_amp(x) for x in as_list(v)] if k in ("Action", "NotAction", "Resource", "NotResource") else v
                     for k, v in raw.items()}
            if isinstance(clean.get("Condition"), Unknown):
                clean["Condition"] = {"tf": {str(clean["Condition"]): []}}
            value = parse_statement({k: v for k, v in clean.items() if k != "Principal"})
            doc.statements.append(SrcStatement(doc.file, 0, 0, "none", raw, [value], hold=doc.hold, index=i, trust=clean, whole=[clean]))

    def _finish(self, st, raw, res_node, m, file, scope, action_nodes=()):
        raw = {k: ([_amp(x) for x in as_list(v)] if k in ("Action", "NotAction", "Resource", "NotResource") else v)
               for k, v in raw.items()}
        for key in ("Action", "NotAction"):
            if any(is_unknown(a) for a in raw.get(key) or []):
                st.hold = "its action list is computed, not written out"
        if any(computed(n) for n in action_nodes if n is not None):
            st.hold = "its action list is computed, not written out"
        if isinstance(raw.get("Condition"), Unknown):
            raw["Condition"] = {"tf": {str(raw["Condition"]): []}}
        st.trust = raw
        st.whole.append(raw)
        st.values.append(parse_statement({k: v for k, v in raw.items() if k != "Principal"}))
        if res_node is not None:
            text = self.texts[file]
            for n in res_node.items if res_node.kind == "tup" else [res_node]:
                if computed(n):
                    continue  # its text stands for all of its values, not for one
                for v in as_list(m.eval(n, scope)):
                    st.raw_resources[_amp(v)] = text[n.start:n.end]

    # ---- names for ARNs ---------------------------------------------------
    def symbols(self, module: Module) -> dict[str, str]:
        """ARN -> Terraform expression usable inside `module`."""
        out = {}
        for r in self.resources:
            arn = r["values"].get("arn")
            if r["module"] is module and r["single"] and isinstance(arn, str) and not is_unknown(arn):
                out[arn] = f"{r['type']}.{r['name']}.arn"
        return out


def _amp(value) -> str:
    """aws_iam_policy_document writes policy variables as &{...}."""
    return re.sub(r"&\{([^}]*)\}", r"${\1}", str(value))


def _flatten_state(doc: dict) -> dict[str, dict]:
    """address -> attribute values from `terraform show -json` (state or plan)."""
    values = doc.get("values") or (doc.get("prior_state") or {}).get("values") or {}
    out, todo = {}, [values.get("root_module") or {}]
    while todo:
        mod = todo.pop()
        for r in mod.get("resources") or []:
            out[r["address"]] = r.get("values") or {}
        todo += mod.get("child_modules") or []
    return out
