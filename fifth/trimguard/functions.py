"""Terraform's operators and functions, for values the source settles by itself.

Every function here gives what Terraform would give, or raises. The caller turns an error into "unknown", so a value this
file cannot work out is never guessed.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import itertools
import json
import math
import posixpath
import re
from datetime import date
from urllib.parse import quote_plus

import yaml

_ORDER = ({"||"}, {"&&"}, {"==", "!="}, {"<", ">", "<=", ">="}, {"+", "-"}, {"*", "/", "%"})


def operate(parts: list, value, branch=None):
    """The result of a flat list such as [node, "+", node, "?", node, ":", node].

    `value` evaluates one node and fails when it is not settled. `branch` does the same for the side a condition chooses,
    which may stay partly unknown.
    """
    look = branch or value
    if "?" in parts:
        at, depth = parts.index("?"), 0
        for i in range(at + 1, len(parts)):
            if parts[i] == "?":
                depth += 1
            elif parts[i] == ":":
                if depth == 0:
                    sides = parts[at + 1:i], parts[i + 1:]
                    if not truth(operate(parts[:at], value)):
                        sides = sides[::-1]
                    side = lambda some: operate(some, value, look) if len(some) > 1 else look(some[0])
                    chosen = side(sides[0])
                    return _same_type(chosen, _quiet(side, sides[1]), *sides)
                depth -= 1
        raise ValueError("condition without an else")
    for ops in _ORDER:
        at = next((i for i in reversed(range(len(parts))) if isinstance(parts[i], str) and parts[i] in ops), None)
        if at is None:
            continue
        op, left = parts[at], operate(parts[:at], value)
        if op in ("&&", "||"):
            if truth(left) is (op == "||"):
                return op == "||"
            return truth(operate(parts[at + 1:], value))
        return _apply(op, left, operate(parts[at + 1:], value))
    if len(parts) != 1:
        raise ValueError("not an expression")
    return value(parts[0])


def _quiet(work, x):
    """The side a condition does not choose may be wrong without doing any harm."""
    try:
        return work(x)
    except (ValueError, TypeError, ArithmeticError, IndexError, KeyError):
        return None


def _apply(op, a, b):
    if op in ("==", "!="):
        same = a == b and isinstance(a, bool) == isinstance(b, bool)
        if same and isinstance(a, (list, dict)):  # Terraform also compares their types, which are not known here
            raise ValueError("cannot be told")
        return same is (op == "==")
    a, b = _number(a), _number(b)
    if op in ("<", ">", "<=", ">="):
        return {"<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[op]
    return _plain({"+": lambda: a + b, "-": lambda: a - b, "*": lambda: a * b, "/": lambda: a / b,
                   "%": lambda: math.fmod(a, b)}[op]())


def unary(sign: str, value):
    return not truth(value) if sign == "!" else -_number(value)


def truth(v) -> bool:
    if v in ("true", "false") and isinstance(v, str):
        return v == "true"
    if not isinstance(v, bool):
        raise ValueError("not true or false")
    return v


def _number(v):
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ValueError("not a number")
    return _plain(float(v)) if isinstance(v, str) else v


def _plain(v):
    return int(v) if isinstance(v, float) and v.is_integer() else v


def text(v) -> str:
    """A value the way Terraform writes it into a string."""
    if isinstance(v, bool):
        return str(v).lower()
    if v is None or isinstance(v, (list, dict)):
        raise ValueError("not a plain value")
    return str(_plain(v))


def _format(spec, *args):
    left = list(args)

    def one(m):
        if m.group() == "%%":
            return "%"
        flags, verb = m.group(1), m.group(2)
        v = left.pop(0)
        if verb in "vs":
            v, verb = text(v) if not isinstance(v, (list, dict)) else json.dumps(v, separators=(",", ":")), "s"
        elif verb == "q":
            return json.dumps(text(v))
        else:
            v = _number(v)
        return f"%{flags}{verb}" % v
    out = re.sub(r"%([-+ 0#]*\d*(?:\.\d+)?)([a-zA-Z%])", one, spec)
    if left:
        raise ValueError("too many values")
    return out


def _formatlist(spec, *args):
    size = max((len(a) for a in args if isinstance(a, list)), default=1)
    return [_format(spec, *(a[i] if isinstance(a, list) else a for a in args)) for i in range(size)]


def _flat(v):
    return [y for x in v for y in (_flat(x) if isinstance(x, list) else [x])]


def _same_type(chosen, other, *sides):
    """Both sides of a condition get one type. A set wins over [...], but a value of type list wins over a set, and
    which of the two a function or variable gives is not followed here."""
    for v, w, parts in ((chosen, other, sides[0]), (other, chosen, sides[1])):
        if type(v) is list and isinstance(w, Set):
            if len(parts) > 1 or not (parts[0].kind == "tup" or parts[0].kind == "raw" and parts[0].value[:1] == ("for",)):
                raise ValueError("a list or a set")
            return as_set(chosen)
    return chosen


def _unique(v):
    out = []
    for x in v:
        if x not in out:
            out.append(x)
    return out


class Set(list):
    """A Terraform set. Going through one gives each value as its own key, where a list gives positions."""


def as_set(v):
    v = _unique(v)
    return Set(sorted(v) if all(isinstance(x, str) for x in v) else v)


def rows(v) -> list[tuple]:
    """(key, value) pairs in the order in which Terraform goes through a collection."""
    if isinstance(v, dict):
        return [(k, v[k]) for k in sorted(v)]
    return [(x, x) for x in v] if isinstance(v, Set) else list(enumerate(v))


def _found(m):
    if not m:
        raise ValueError("no match")
    return m.groupdict() or (list(m.groups()) if m.groups() else m.group())


def _yaml(s):
    def plain(v):
        if isinstance(v, dict):
            return {text(k): plain(x) for k, x in v.items()}
        if isinstance(v, list):
            return [plain(x) for x in v]
        return f"{v:%Y-%m-%dT%H:%M:%SZ}" if isinstance(v, date) else v
    return plain(yaml.safe_load(s))


def _replace(s, old, new):
    if len(old) > 1 and old.startswith("/") and old.endswith("/"):
        return re.sub(old[1:-1], re.sub(r"\$\{?(\w+)\}?", r"\\g<\1>", new.replace("\\", "\\\\")), s)
    return s.replace(old, new)


def _slice(v, a, b):
    if not 0 <= a <= b <= len(v):
        raise ValueError("outside the list")
    return v[a:b]


def _range(*a):
    out = list(range(*a))
    if len(out) > 1024:
        raise ValueError("too long")
    return out


def _only(v):
    if len(v) > 1:
        raise ValueError("more than one")
    return v[0] if v else None


def _title(s):
    """A letter goes up after anything but a letter, a digit or an underscore, as in Go."""
    out, last = [], " "
    for c in s:
        out.append(c.upper() if (not (last.isalnum() or last == "_") if last.isascii() else last.isspace()) else c)
        last = c
    return "".join(out)


def _dirname(s):
    head = s[:s.rfind("/") + 1]
    return posixpath.normpath(head).replace("//", "/") if head else "."


def _basename(s):
    return s.rstrip("/").rsplit("/", 1)[-1] or ("/" if s else ".")


def _hash(name):
    return lambda s: hashlib.new(name, s.encode()).hexdigest()


def _digest(name):
    return lambda s: base64.b64encode(hashlib.new(name, s.encode()).digest()).decode()


def _part(base, bits, number):
    """The numbered part of an address range that is `bits` longer."""
    size = base.prefixlen + bits
    if size > base.max_prefixlen or not 0 <= number < 2 ** bits:
        raise ValueError("does not fit")
    return ipaddress.ip_network((int(base.network_address) + (number << (base.max_prefixlen - size)), size))


def _cidrsubnet(prefix, bits, number):
    return str(_part(ipaddress.ip_network(prefix, strict=False), int(bits), int(number)))


def _cidrsubnets(prefix, *bits):
    base = ipaddress.ip_network(prefix, strict=False)
    out, at = [], int(base.network_address)
    for b in map(int, bits):
        step = 1 << (base.max_prefixlen - base.prefixlen - b)
        at = -(-at // step) * step  # on a whole multiple of its own size
        net = ipaddress.ip_network((at, base.prefixlen + b))
        if not net.subnet_of(base):
            raise ValueError("does not fit")
        out.append(str(net))
        at += step
    return out


def _cidrhost(prefix, number):
    base = ipaddress.ip_network(prefix, strict=False)
    if not -base.num_addresses <= number < base.num_addresses:
        raise ValueError("does not fit")
    return str(base[int(number)])


def _transpose(m):
    out = {}
    for k in sorted(m):
        for x in m[k]:
            out.setdefault(x, set()).add(k)
    return {k: sorted(out[k]) for k in sorted(out)}


def _product(*v):
    """All combinations. One set among the lists is enough to make the result a set, which has an order of its own."""
    out = [list(x) for x in itertools.product(*v)]
    return Set(sorted(_unique(out))) if any(isinstance(x, Set) for x in v) else out


def _index(v, x):
    return v.index(x)


FUNCTIONS = {
    "abs": lambda v: abs(_number(v)), "ceil": lambda v: math.ceil(_number(v)), "floor": lambda v: math.floor(_number(v)),
    "max": lambda *v: max(map(_number, v)), "min": lambda *v: min(map(_number, v)),
    "alltrue": lambda v: all(map(truth, v)), "anytrue": lambda v: any(map(truth, v)),
    "base64decode": lambda v: base64.b64decode(v).decode(), "base64encode": lambda v: base64.b64encode(v.encode()).decode(),
    "coalesce": lambda *v: next(x for x in v if x not in (None, "")),
    "coalescelist": lambda *v: next(x for x in v if x), "compact": lambda v: [x for x in v if x not in (None, "")],
    "concat": lambda *v: [x for y in v for x in y], "contains": lambda v, x: x in v, "distinct": _unique,
    "element": lambda v, i: v[i % len(v)], "endswith": lambda s, x: s.endswith(x), "flatten": _flat,
    "format": _format, "formatlist": _formatlist, "index": _index, "join": lambda s, v: s.join(map(text, v)),
    "jsondecode": json.loads, "keys": sorted, "length": len, "lower": lambda s: s.lower(),
    "merge": lambda *v: {k: x for m in v if m is not None for k, x in m.items()},
    "one": _only, "range": _range, "regex": lambda p, s: _found(re.search(p, s)),
    "regexall": lambda p, s: list(map(_found, re.finditer(p, s))),
    "replace": _replace, "reverse": lambda v: v[::-1], "setintersection": lambda a, *v: as_set([x for x in a if all(x in y for y in v)]),
    "setsubtract": lambda a, b: as_set([x for x in a if x not in b]), "setunion": lambda *v: as_set([x for y in v for x in y]),
    "slice": _slice, "sort": sorted, "split": lambda sep, s: s.split(sep), "startswith": lambda s, x: s.startswith(x),
    "strcontains": lambda s, x: x in s, "substr": lambda s, a, n: s[a:] if n < 0 else s[a:a + n],
    "sum": lambda v: _plain(sum(map(_number, v))), "title": _title,
    "tobool": truth, "tolist": list, "tomap": dict, "tonumber": _number, "toset": as_set, "tostring": text,
    "trim": lambda s, c: s.strip(c), "trimprefix": lambda s, x: s.removeprefix(x), "trimspace": lambda s: s.strip(),
    "trimsuffix": lambda s, x: s.removesuffix(x), "upper": lambda s: s.upper(), "values": lambda m: [m[k] for k in sorted(m)],
    "yamldecode": _yaml, "zipmap": lambda k, v: dict(zip(k, v, strict=True)),
    "basename": _basename, "dirname": _dirname, "strrev": lambda s: s[::-1], "chomp": lambda s: s.rstrip("\r\n"),
    "indent": lambda n, s: s.replace("\n", "\n" + " " * n), "urlencode": lambda s: quote_plus(s, safe=""),
    "md5": _hash("md5"), "sha1": _hash("sha1"), "sha256": _hash("sha256"), "sha512": _hash("sha512"),
    "base64sha256": _digest("sha256"), "base64sha512": _digest("sha512"),
    "chunklist": lambda v, n: [v[i:i + n] for i in range(0, len(v), n)] if n else [v], "transpose": _transpose,
    "setproduct": _product,
    "cidrsubnet": _cidrsubnet, "cidrsubnets": _cidrsubnets, "cidrhost": _cidrhost,
    "nonsensitive": lambda v: v, "sensitive": lambda v: v,
}
