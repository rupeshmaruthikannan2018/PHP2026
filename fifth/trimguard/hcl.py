"""A small HCL reader that remembers where everything is, so files can be edited in place.

Only the text being changed is touched: comments, spacing and every other block stay
exactly as their author wrote them.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field


class HclError(ValueError):
    pass


@dataclass
class Node:
    """kind: lit, tmpl, obj, tup, call, ref, raw. start and end are offsets into the file."""
    kind: str
    start: int
    end: int
    value: object = None
    items: list = field(default_factory=list)


@dataclass
class Attr:
    name: str
    start: int
    end: int
    expr: Node


@dataclass
class Block:
    type: str
    labels: list
    start: int
    end: int
    attrs: dict = field(default_factory=dict)
    blocks: list = field(default_factory=list)
    file: str = ""

    def children(self, kind: str) -> list:
        return [b for b in self.blocks if b.type == kind]


_IDENT = re.compile(r"[^\W\d][\w-]*")
_NUM = re.compile(r"\d+(\.\d+)?([eE][+-]?\d+)?")
_HEREDOC = re.compile(r"<<(-?)([A-Za-z_]\w*)[ \t]*\r?\n")
_ESC = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\"}
_BINARY = ("==", "!=", "<=", ">=", "&&", "||", "+", "-", "*", "/", "%", "<", ">", "?")


class Parser:
    def __init__(self, text: str, name: str = ""):
        self.s, self.i, self.name = text, 0, name

    def fail(self, why: str):
        raise HclError(f"{self.name}:{self.s.count(chr(10), 0, self.i) + 1}: {why}")

    def ws(self, newlines: bool = True):
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c in " \t\r" or (newlines and c == "\n"):
                self.i += 1
            elif c == "#" or s.startswith("//", self.i):
                j = s.find("\n", self.i)
                self.i = len(s) if j < 0 else j
            elif s.startswith("/*", self.i):
                j = s.find("*/", self.i)
                if j < 0:
                    self.fail("unclosed comment")
                self.i = j + 2
            else:
                return

    def peek(self, text: str) -> bool:
        return self.s.startswith(text, self.i)

    def eat(self, text: str):
        if not self.peek(text):
            self.fail(f"expected {text!r}")
        self.i += len(text)

    def ident(self) -> str:
        m = _IDENT.match(self.s, self.i)
        if not m:
            self.fail("expected a name")
        self.i = m.end()
        return m.group()

    def body(self, block: Block, top: bool = False):
        while True:
            self.ws()
            if self.i >= len(self.s):
                if top:
                    return
                self.fail("unclosed block")
            if self.peek("}"):
                if top:
                    self.fail("unexpected }")
                return
            start = self.i
            name = self.ident()
            self.ws(False)
            if self.peek("=") and not self.peek("=="):
                self.i += 1
                self.ws(False)
                expr = self.expr(False)
                block.attrs[name] = Attr(name, start, expr.end, expr)
                continue
            labels = []
            while not self.peek("{"):
                if self.peek('"'):
                    node = self.string()
                    labels.append(str(node.value))
                else:
                    labels.append(self.ident())
                self.ws(False)
            self.eat("{")
            child = Block(name, labels, start, 0, file=self.name)
            self.body(child)
            self.eat("}")
            child.end = self.i
            block.blocks.append(child)

    def expr(self, multiline: bool) -> Node:
        """`multiline`: inside brackets, where a line break does not end the expression."""
        start = self.i
        node = self.term(multiline)
        mark = self.i
        self.ws(multiline)
        if not any(self.peek(op) for op in _BINARY) or self.peek("=>"):
            self.i = mark
            return node
        parts = [node]
        while True:
            self.ws(multiline)
            op = next((o for o in (*_BINARY, ":") if self.peek(o)), None)
            if op is None or (op == ":" and not any(p == "?" for p in parts if isinstance(p, str))):
                break
            parts.append(op)
            self.i += len(op)
            self.ws(multiline)
            parts.append(self.term(multiline))
            mark = self.i
        self.i = mark
        return Node("raw", start, mark, None, [p for p in parts if isinstance(p, Node)])

    def term(self, multiline: bool) -> Node:
        s, start = self.s, self.i
        if start >= len(s):
            self.fail("unexpected end of file")
        c = s[start]
        if c == '"':
            node = self.string()
        elif s.startswith("<<", start):
            return self.heredoc()
        elif c in "!-":
            self.i += 1
            self.ws(multiline)
            inner = self.term(multiline)
            if c == "-" and inner.kind == "lit" and isinstance(inner.value, (int, float)):
                return Node("lit", start, self.i, -inner.value)
            return Node("raw", start, self.i, None, [inner])
        elif c == "(":
            self.i += 1
            self.ws()
            inner = self.expr(True)
            self.ws()
            self.eat(")")
            node = Node("raw", start, self.i, None, [inner]) if inner.kind == "raw" else \
                Node(inner.kind, start, self.i, inner.value, inner.items)
        elif c == "[":
            node = self.tuple()
        elif c == "{":
            node = self.object()
        elif c.isdigit():
            m = _NUM.match(s, start)
            self.i = m.end()
            node = Node("lit", start, self.i, float(m.group()) if m.group(1) or m.group(2) else int(m.group()))
        else:
            name = self.ident()
            while self.peek("::"):
                self.i += 2
                name += "::" + self.ident()
            if self.peek("("):
                node = self.call(name, start)
            elif name in ("true", "false", "null"):
                node = Node("lit", start, self.i, {"true": True, "false": False, "null": None}[name])
            else:
                node = Node("ref", start, self.i, name)
        return self.traverse(node, start)

    def traverse(self, node: Node, start: int) -> Node:
        while self.i < len(self.s):
            if self.peek("...") or not (self.peek(".") or self.peek("[")):
                break
            if self.peek("["):
                self.i += 1
                self.ws()
                if self.peek("*"):
                    self.i += 1
                    part = Node("lit", self.i - 1, self.i, "*")
                else:
                    part = self.expr(True)
                self.ws()
                self.eat("]")
                step = ("index", part)
            else:
                self.i += 1
                if self.peek("*"):
                    self.i += 1
                    step = ("attr", "*")
                else:
                    m = re.compile(r"[\w-]+").match(self.s, self.i)
                    if not m:
                        self.fail("expected an attribute name")
                    self.i = m.end()
                    step = ("attr", m.group())
            if node.kind == "path":
                node.items.append(step)
                node.end = self.i
            else:
                node = Node("path", start, self.i, node, [step])
        return node

    def call(self, name: str, start: int) -> Node:
        self.eat("(")
        args = []
        while True:
            self.ws()
            if self.peek(")"):
                break
            args.append(self.expr(True))
            self.ws()
            if self.peek("..."):
                self.i += 3
                args[-1] = Node("raw", args[-1].start, self.i, None, [args[-1]])
                self.ws()
            if self.peek(","):
                self.i += 1
        self.eat(")")
        return Node("call", start, self.i, name, args)

    def _skip_for(self, close: str, start: int) -> Node:
        """A `for` expression is kept as text: its result needs real evaluation."""
        depth = 1
        while depth:
            self.ws()
            if self.i >= len(self.s):
                self.fail("unclosed for expression")
            if self.peek('"'):
                self.string()
            elif self.peek("<<") and _HEREDOC.match(self.s, self.i):
                self.heredoc()
            else:
                c = self.s[self.i]
                depth += (c in "[{(") - (c in "]})")
                self.i += 1
        return Node("raw", start, self.i)

    def tuple(self) -> Node:
        start = self.i
        self.eat("[")
        self.ws()
        if re.compile(r"for\b").match(self.s, self.i):
            return self._skip_for("]", start)
        items = []
        while True:
            self.ws()
            if self.peek("]"):
                break
            items.append(self.expr(True))
            self.ws()
            if self.peek(","):
                self.i += 1
            elif not self.peek("]"):
                self.fail("expected , or ]")
        self.eat("]")
        return Node("tup", start, self.i, None, items)

    def object(self) -> Node:
        start = self.i
        self.eat("{")
        self.ws()
        if re.compile(r"for\b").match(self.s, self.i):
            return self._skip_for("}", start)
        items = []
        while True:
            self.ws()
            if self.peek("}"):
                break
            key = self.expr(True)
            if key.kind == "ref":
                key = Node("lit", key.start, key.end, key.value)
            self.ws()
            if self.peek("="):
                self.i += 1
            else:
                self.eat(":")
            self.ws()
            value = self.expr(False)
            items.append((key, value))
            self.ws()
            if self.peek(","):
                self.i += 1
        self.eat("}")
        return Node("obj", start, self.i, None, items)

    def _interpolation(self) -> Node | None:
        """Called just after `${` or `%{`. Returns None for template directives."""
        directive = self.s[self.i - 2] == "%"
        if self.peek("~"):
            self.i += 1
        if directive:
            depth = 1
            while depth:
                if self.i >= len(self.s):
                    self.fail("unclosed template directive")
                if self.peek('"'):
                    self.string()
                    continue
                depth += (self.s[self.i] == "{") - (self.s[self.i] == "}")
                self.i += 1
            return None
        self.ws()
        node = self.expr(True)
        self.ws()
        if self.peek("~"):
            self.i += 1
        self.eat("}")
        return node

    def string(self) -> Node:
        start, s = self.i, self.s
        self.eat('"')
        parts, buf = [], []
        while True:
            if self.i >= len(s) or s[self.i] == "\n":
                self.fail("unclosed string")
            c = s[self.i]
            if c == '"':
                self.i += 1
                break
            if c == "\\" and self.i + 1 < len(s):
                n = s[self.i + 1]
                if n in "uU":
                    size = 4 if n == "u" else 8
                    buf.append(chr(int(s[self.i + 2:self.i + 2 + size], 16)))
                    self.i += 2 + size
                else:
                    buf.append(_ESC.get(n, n))
                    self.i += 2
            elif s.startswith(("$${", "%%{"), self.i):
                buf.append(s[self.i + 1:self.i + 3])
                self.i += 3
            elif s.startswith(("${", "%{"), self.i):
                self.i += 2
                if buf:
                    parts.append("".join(buf))
                    buf = []
                parts.append(self._interpolation())
            else:
                buf.append(c)
                self.i += 1
        if not parts:
            return Node("lit", start, self.i, "".join(buf))
        if buf:
            parts.append("".join(buf))
        return Node("tmpl", start, self.i, None, parts)

    def heredoc(self) -> Node:
        start = self.i
        m = _HEREDOC.match(self.s, start)
        if not m:
            self.fail("bad heredoc")
        end = re.compile(rf"^[ \t]*{re.escape(m.group(2))}[ \t]*$", re.M).search(self.s, m.end())
        if not end:
            self.fail("unclosed heredoc")
        body_start, body_end = m.end(), end.start()
        parts, buf = [], []
        self.i = body_start
        while self.i < body_end:
            if self.s.startswith(("$${", "%%{"), self.i):
                buf.append(self.s[self.i + 1:self.i + 3])
                self.i += 3
            elif self.s.startswith(("${", "%{"), self.i):
                self.i += 2
                if buf:
                    parts.append("".join(buf))
                    buf = []
                parts.append(self._interpolation())
            else:
                buf.append(self.s[self.i])
                self.i += 1
        if buf:
            parts.append("".join(buf))
        self.i = end.end()
        if all(isinstance(p, str) for p in parts):
            return Node("lit", start, self.i, "".join(parts), [("heredoc", body_start, body_end)])
        return Node("tmpl", start, self.i, ("heredoc", body_start, body_end), parts)


def parse(text: str, name: str = "") -> Block:
    parser = Parser(text, name)
    if text.startswith("\ufeff"):
        parser.i = 1
    root = Block("root", [], 0, len(text), file=name)
    parser.body(root, top=True)
    return root


def quote(value: str) -> str:
    """Write a plain string as an HCL string literal."""
    out = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return '"' + out.replace("${", "$${").replace("%{", "%%{") + '"'
