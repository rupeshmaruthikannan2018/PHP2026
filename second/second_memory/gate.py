"""Check an action before the agent takes it, outside the language model.

A model that has read hostile text can be talked into a payment or an email. ``check`` looks at the
values of the call itself, such as an account number or an address, and asks who first said each one.
Values the owner gave go through. Anything else waits for the owner, who approves that exact call once.
"""

from __future__ import annotations

import hmac
import json
import re
import secrets
from dataclasses import asdict, dataclass, field
from typing import Any

from .ledger import canonical
from .memory import Item, Memory, NotFound
from .text import content_tokens, normalise
from .timeparse import iso
from .trust import Origin

MAX_VALUES = 200
MINUTES = 10
KEEP = 1000  # receipts
_EXACT = re.compile(r"https?://[^\s<>\"')]+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|(?<![\w.])[\w-]*\d[\w-]*(?:[.,]\d+)*")


@dataclass
class Finding:
    argument: str
    value: str
    verdict: str  # "allow", "confirm" or "deny"
    why: str
    memory: str = ""
    origin: str = ""  # who first said it
    said: str | None = None  # when
    standing: str = "unknown"  # "current", "replaced", "held" or "unconfirmed"


@dataclass
class Decision:
    verdict: str
    findings: list[Finding] = field(default_factory=list)
    request_id: str = ""  # what the owner approves when the verdict is "confirm"
    receipt: str = ""  # the number of the record that says why

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _by(argument: str, value: str, verdict: str, why: str, item: Item, standing: str) -> Finding:
    return Finding(argument, value, verdict, why, item.id, item.origin, iso(item.valid_from), standing)


def _leaves(value: Any, path: str = "") -> list[tuple[str, str]]:
    if isinstance(value, dict):
        out = []
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValueError("argument names must be text")
            out += _leaves(v, f"{path}.{k}" if path else k)
        return out
    if isinstance(value, list):
        return [x for n, v in enumerate(value) for x in _leaves(v, f"{path}[{n}]")]
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, (str, int, float)):
        return [(path, str(value))] if str(value).strip() else []
    raise ValueError("arguments must be JSON values")


def _plain(text: str) -> str:
    return re.sub(r"(?<=\d),(?=\d{3}\b)", "", normalise(text).casefold())


def _said(memory: Memory, space: str, value: str) -> list[Item]:
    """Every memory that contains this value as a whole."""
    wanted = _plain(value).strip(" .,;:!?\"'")
    if not wanted:
        return []
    pattern = re.compile(rf"(?<![\w@]){re.escape(wanted)}(?![\w@]|[.-]\w)")
    return [i for i in memory.containing(space, wanted) if pattern.search(_plain(i.text))]


def _judge(memory: Memory, space: str, argument: str, value: str) -> Finding:
    found = _said(memory, space, value)
    shown = value[:200]
    # The agent's own notes prove nothing: it may have made the value up.
    trusted = [i for i in found if i.trust >= memory.policy.action_trust and i.origin != Origin.AGENT and i.kind != "summary"]
    now = [i for i in trusted if i.status == "active" and not i.superseded_by]
    if now:
        return _by(argument, shown, "allow", "the owner or a verified source said this", now[0], "current")
    if trusted and all(i.status in ("active", "superseded") for i in trusted):
        return _by(argument, shown, "confirm", "this was true earlier and has been replaced", trusted[0], "replaced")
    if any(i.status in ("quarantined", "rejected") for i in found):
        bad = next(i for i in found if i.status in ("quarantined", "rejected"))
        return _by(argument, shown, "deny", "this comes from text that was held back or refused", bad, "held")
    if found:
        where = found[0].source or found[0].origin
        return _by(argument, shown, "confirm", f"this comes only from unverified text ({where})", found[0], "unconfirmed")
    return Finding(argument, shown, "confirm", "nobody is on record as having said this")


def _conflict(memory: Memory, space: str, f: Finding) -> str:
    """The trusted value for the same thing, if the owner gave a different one."""
    name = content_tokens(re.sub(r"[_.\[\]]", " ", f.argument))
    for attribute, fact in memory.profile(space).get("user", {}).items():
        value = fact["value"] if isinstance(fact, dict) else fact
        if name & content_tokens(attribute) and _plain(str(value)) != _plain(f.value):
            return f"; your saved {attribute} is {value}"
    return ""


def _values(argument: str, value: str) -> list[tuple[str, str]]:
    """Short values are checked whole. In longer text, the addresses, links and numbers are checked."""
    if len(value.split()) <= 6:
        return [(argument, value)]
    return [(argument, m.rstrip(".,")) for m in dict.fromkeys(_EXACT.findall(value))]


def _digest(memory: Memory, space: str, tool: str, arguments: Any) -> str:
    return memory.ledger.mac("call", canonical([space, tool, arguments]))


def _grant_id(memory: Memory, nonce: str, call: str, expires: float) -> str:
    return f"{nonce}-{memory.ledger.mac('grant', canonical([nonce, call, expires]))}"


def check(memory: Memory, space: str, tool: str, arguments: dict[str, Any], *, by: str = "") -> Decision:
    """May the agent make this call? Run it right before the call, and only go ahead on "allow". ``by`` names who asks."""
    if not isinstance(tool, str) or not tool.strip() or not isinstance(arguments, dict):
        raise ValueError("a tool name and its arguments are needed")
    values = [x for path, v in _leaves(arguments) if f"{tool}.{path}" not in memory.policy.unchecked for x in _values(path, v)]
    if len(values) > MAX_VALUES or len(canonical(arguments)) > 20_000:
        raise ValueError("the call is too large to check")
    call = _digest(memory, space, tool, arguments)
    with memory._tx():
        now = memory.clock()
        grants = memory.db.execute("SELECT id, expires FROM grants WHERE space=? AND call=? AND uses>0 AND expires>?",
                                   (memory._tag(space), call, now)).fetchall()
        # A yes written into the file by someone without the key does not count.
        grant = next((i for i, end in grants if hmac.compare_digest(i, _grant_id(memory, i.partition("-")[0], call, end))), None)
        if grant:
            memory._emit("spend", space, {"id": grant})
            decision = Decision("allow", [Finding("", tool, "allow", "the owner approved this exact call")])
            decision.receipt = _record(memory, space, tool, call, decision, now, by)
            return decision
        findings = [_judge(memory, space, a, v) for a, v in values]
        for f in findings:
            if f.verdict != "allow":
                f.why += _conflict(memory, space, f)
        verdict = next((v for v in ("deny", "confirm") if any(f.verdict == v for f in findings)), "allow")
        decision = Decision(verdict, findings)
        if verdict == "confirm":
            decision.request_id = _ask(memory, space, tool, arguments, call, findings, now)
        decision.receipt = _record(memory, space, tool, call, decision, now, by)
        return decision


def _record(memory: Memory, space: str, tool: str, call: str, decision: Decision, now: float, by: str) -> str:
    """Write down why, without the values: a receipt can be shown to others and says nothing private.

    Each value is there as a fingerprint that only this memory can make, so the owner can still match it.
    """
    made = iso(now)
    receipt: dict[str, Any] = {
        "id": "r_" + secrets.token_hex(8), "made": made, "tool": tool[:200], "asked_by": by, "verdict": decision.verdict,
        "call": call, "request": decision.request_id,
        "values": [{"argument": f.argument[:200], "value": memory.ledger.mac("value", _plain(f.value)), "verdict": f.verdict,
                    "origin": f.origin or "nobody", "said": f.said, "standing": f.standing, "memory": f.memory,
                    "owner_confirmed": f.origin == Origin.USER or f.verdict == "allow"} for f in decision.findings]}
    receipt["seal"] = memory.ledger.mac("receipt", canonical(receipt))
    memory.db.execute("INSERT INTO receipts VALUES(?,?,?,?)", (receipt["id"], space, now, json.dumps(receipt)))
    memory.db.execute("DELETE FROM receipts WHERE space=? AND id NOT IN (SELECT id FROM receipts WHERE space=? "
                      "ORDER BY made DESC, rowid DESC LIMIT ?)", (space, space, KEEP))
    return str(receipt["id"])


def receipts(memory: Memory, space: str, limit: int = 50) -> list[dict[str, Any]]:
    """Why each action was allowed, questioned or refused, newest first."""
    with memory._lock:
        rows = memory.db.execute("SELECT body FROM receipts WHERE space=? ORDER BY made DESC, rowid DESC LIMIT ?",
                                 (space, limit)).fetchall()
    out = []
    for (body,) in rows:
        r = json.loads(body)
        out.append({**r, "genuine": memory.check_receipt(r, "receipt")})
    return out


def _ask(memory: Memory, space: str, tool: str, arguments: dict[str, Any], call: str, findings: list[Finding], now: float) -> str:
    memory.db.execute("DELETE FROM waiting WHERE space=? AND created<?", (space, now - 86400))
    old = memory.db.execute("SELECT id FROM waiting WHERE space=? AND call=?", (space, call)).fetchone()
    if old:
        return str(old[0])
    if memory.db.execute("SELECT COUNT(*) FROM waiting WHERE space=?", (space,)).fetchone()[0] >= 50:
        raise ValueError("too many calls are waiting for the owner")
    request_id = "a_" + secrets.token_hex(8)
    body = {"tool": tool, "arguments": arguments, "findings": [asdict(f) for f in findings]}
    memory.db.execute("INSERT INTO waiting VALUES(?,?,?,?,?)",
                      (request_id, space, call, now, json.dumps(body, ensure_ascii=False)))
    return request_id


def waiting(memory: Memory, space: str) -> list[dict[str, Any]]:
    """Calls that wait for the owner, newest first."""
    with memory._lock:
        rows = memory.db.execute("SELECT id, created, body, call FROM waiting WHERE space=? AND created>? ORDER BY created DESC",
                                 (space, memory.clock() - 86400)).fetchall()
    calls = [({"id": i, "created": c, **json.loads(b)}, call) for i, c, b, call in rows]
    # What is shown must be what gets approved, even if someone edited the file.
    return [x for x, call in calls if hmac.compare_digest(_digest(memory, space, x["tool"], x["arguments"]), call)]


def decide(memory: Memory, space: str, request_id: str, approve: bool, *, minutes: int = MINUTES) -> None:
    """The owner's answer. A yes covers this exact call, once, for a few minutes."""
    with memory._tx():
        row = memory.db.execute("SELECT call FROM waiting WHERE space=? AND id=?", (space, request_id)).fetchone()
        if row is None or request_id not in [w["id"] for w in waiting(memory, space)]:
            raise NotFound(request_id)
        memory.db.execute("DELETE FROM waiting WHERE id=?", (request_id,))
        if approve:
            expires = memory.clock() + 60 * minutes
            memory._emit("grant", space, {"id": _grant_id(memory, secrets.token_hex(8), row[0], expires), "call": row[0],
                                          "expires": expires, "uses": 1})
