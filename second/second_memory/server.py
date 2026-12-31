"""A small web server: a JSON API and the page that uses it. Standard library only."""

from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import Callable
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import apps, backup, bring, chat, context, forgetting, gate, imports, links, llm, upcoming, upkeep
from .locked import ERRORS
from .memory import Memory, NotFound
from .pool import MemoryPool
from .timeparse import to_epoch
from .trust import Origin

MAX_BODY = 200_000
MAX_IMPORT = 20_000_000
BIG = ("/api/import", "/api/restore", "/api/bring/preview", "/api/bring/keep")
WEB = Path(__file__).parent / "web"
PAGES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css"),
         "/lang.js": ("lang.js", "text/javascript")}


@dataclass(frozen=True)
class Access:
    """What a token may do. An agent may read and write, but may not speak as the owner."""

    space: str
    role: str  # "owner" or "agent"
    app: apps.App | None = None  # a connected app: an agent that sees only what the owner allows


class Denied(Exception):
    pass


def _text(body: dict[str, Any], name: str, default: str | None = None) -> str:
    value = body.get(name, default)
    if not isinstance(value, str):
        raise ValueError(f"'{name}' must be text")
    return value


def _maybe(body: dict[str, Any], name: str) -> str | None:
    return None if body.get(name) is None else _text(body, name)


def _number(body: dict[str, Any], name: str, default: int) -> int:
    value = body.get(name, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"'{name}' must be a whole number")
    return value


def _whole(query: dict[str, Any], name: str, default: int) -> int:
    """A number from an address, where everything is text."""
    return int(query.get(name, default))


def _ids(body: dict[str, Any], name: str) -> list[str]:
    value = body.get(name, [])
    if not isinstance(value, list) or not all(isinstance(i, str) for i in value):
        raise ValueError(f"'{name}' must be a list of memory ids")
    return value


class Api:
    def __init__(self, memory: Memory | MemoryPool, tokens: dict[str, Access], chat: llm.Chat | None = None) -> None:
        self.source = memory
        self.tokens = tokens
        self.chat = chat
        self.routes: dict[tuple[str, str], tuple[Callable[[Memory, Access, dict[str, Any]], Any], bool]] = {
            ("GET", "/api/state"): (self.state, False), ("GET", "/api/items"): (self.items, True),
            ("GET", "/api/history"): (self.history, True), ("POST", "/api/remember"): (self.remember, False),
            ("POST", "/api/recall"): (self.recall, False), ("POST", "/api/answer"): (self.answer, False),
            ("POST", "/api/derive"): (self.derive, False), ("POST", "/api/review"): (self.review, True),
            ("POST", "/api/pin"): (self.pin, True), ("POST", "/api/forget"): (self.forget, True),
            ("POST", "/api/verify"): (self.verify, True), ("POST", "/api/rollback"): (self.rollback, True),
            ("GET", "/api/export"): (self.export, True), ("POST", "/api/export"): (self.export_part, True),
            ("GET", "/api/notes"): (self.notes, True), ("POST", "/api/correct"): (self.correct, True),
            ("POST", "/api/teach"): (self.teach, True),
            ("POST", "/api/confirm"): (self.confirm, True),
            ("POST", "/api/unsure"): (self.unsure, True), ("POST", "/api/erase_on"): (self.erase_on, True),
            ("POST", "/api/observe"): (self.observe, True), ("POST", "/api/check"): (self.check, False),
            ("GET", "/api/calls"): (self.calls, True), ("POST", "/api/decide"): (self.decide, True),
            ("POST", "/api/forget/plan"): (self.plan, True), ("POST", "/api/forget/cut"): (self.cut, True),
            ("GET", "/api/backup"): (self.backup, True), ("POST", "/api/restore"): (self.restore, True),
            ("POST", "/api/undo"): (self.undo, True),
            ("GET", "/api/why"): (self.why, True), ("GET", "/api/learned"): (self.learned, True),
            ("POST", "/api/intent"): (self.intent, True),
            ("POST", "/api/still_true"): (self.still_true, True), ("POST", "/api/vouch"): (self.vouch, True),
            ("GET", "/api/overview"): (self.overview, True), ("POST", "/api/merge"): (self.merge, True),
            ("POST", "/api/still_so"): (self.still_so, True), ("GET", "/api/receipts"): (self.receipts, True),
            ("POST", "/api/receipts/check"): (self.genuine, True), ("GET", "/api/brief"): (self.brief, False),
            ("POST", "/api/label"): (self.label, True), ("POST", "/api/import"): (self.load, True),
            ("GET", "/api/coming"): (self.coming, False), ("POST", "/api/coming/done"): (self.done, True),
            ("GET", "/api/coming/calendar"): (self.calendar, True), ("POST", "/api/scan"): (self.scan, True),
            ("POST", "/api/bring/preview"): (self.preview, True), ("POST", "/api/bring/keep"): (self.keep, True),
            ("GET", "/api/apps"): (self.apps, True), ("GET", "/api/apps/visits"): (self.visits, True),
            ("POST", "/api/apps/add"): (self.add_app, True), ("POST", "/api/apps/change"): (self.change_app, True),
            ("POST", "/api/apps/remove"): (self.remove_app, True),
        }
        # All that a connected app can reach. A new address stays closed to apps until it is listed here.
        self.for_apps: dict[tuple[str, str], Callable[[Memory, apps.App, dict[str, Any]], Any]] = {
            ("GET", "/api/state"): lambda m, a, b: {"role": "app", "name": a.name, "profile": apps.facts(m, a)},
            ("POST", "/api/recall"): lambda m, a, b: apps.recall(
                m, a, _text(b, "query"), _number(b, "k", 8), _text(b, "purpose", "answer"), _text(b, "session")),
            ("POST", "/api/remember"): lambda m, a, b: apps.remember(
                m, a, _text(b, "text"), _text(b, "origin", "agent"), _text(b, "source", ""), _text(b, "session"),
                _ids(b, "parents")),
            ("POST", "/api/check"): lambda m, a, b: apps.check(m, a, _text(b, "tool"), b.get("arguments", {})),
            ("GET", "/api/brief"): lambda m, a, b: apps.brief(m, a, _whole(b, "words", 300)),
            ("GET", "/api/coming"): lambda m, a, b: apps.due(m, a, _whole(b, "days", 30), _whole(b, "minutes", 0)),
        }

    def access(self, header: str) -> Access | None:
        scheme, _, given = header.partition(" ")
        found = None
        for token, access in self.tokens.items():  # look at every token so timing says nothing
            if scheme == "Bearer" and hmac.compare_digest(token.encode(), given.strip().encode()):
                found = access
        app = apps.by_key(self.source, given.strip()) if isinstance(self.source, Memory) and scheme == "Bearer" else None
        if found is None and app:
            return Access(app.space, "agent", app)
        return found

    def call(self, method: str, path: str, access: Access, body: dict[str, Any]) -> Any:
        if access.app:
            if (method, path) not in self.for_apps:
                raise Denied("an app may not do this")
            assert isinstance(self.source, Memory)
            self.source.expire()
            return self.for_apps[method, path](self.source, access.app, body)
        handler, owner_only = self.routes[method, path]
        if owner_only and access.role != "owner":
            raise Denied("only the owner may do this")
        if isinstance(self.source, MemoryPool):
            with self.source.use(access.space) as m:
                m.expire()
                return handler(m, access, body)
        self.source.expire()
        return handler(self.source, access, body)

    def respond(self, method: str, path: str, access: Access, body: Any) -> tuple[int, Any]:
        """The status and the reply, whatever happens. The web server and the phone app both answer through this."""
        try:
            if not isinstance(body, dict):
                raise ValueError("the request must be a JSON object")
            return HTTPStatus.OK, self.call(method, path, access, body)
        except (Denied, apps.Refused) as e:
            return HTTPStatus.FORBIDDEN, {"error": str(e)}
        except NotFound:
            return HTTPStatus.NOT_FOUND, {"error": "there is no such memory"}
        except llm.ModelError as e:
            return HTTPStatus.BAD_GATEWAY, {"error": str(e)}
        except ERRORS:
            return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "the database is busy or damaged"}
        except (ValueError, TypeError, OverflowError, PermissionError, RecursionError) as e:
            return HTTPStatus.BAD_REQUEST, {"error": str(e)}

    @staticmethod
    def session(a: Access, b: dict[str, Any]) -> str:
        """An agent must name its session. That is how text it read lowers the trust of what it writes next."""
        name = _text(b, "session", "")
        if a.role != "owner" and not name:
            raise ValueError("'session' is required for an agent")
        return name

    def state(self, m: Memory, a: Access, _: dict[str, Any]) -> Any:
        return {"space": a.space, "role": a.role, "profile": m.profile(a.space), "model": self.chat is not None,
                "calls": len(gate.waiting(m, a.space)) if a.role == "owner" else 0,
                **m.stats(a.space)}

    def items(self, m: Memory, a: Access, q: dict[str, Any]) -> Any:
        found = m.items(a.space, status=q.get("status"), kind=q.get("kind"),
                                  limit=min(200, max(1, int(q.get("limit", 50)))), offset=max(0, int(q.get("offset", 0))))
        return [i.to_dict() for i in found]

    def notes(self, m: Memory, a: Access, q: dict[str, Any]) -> Any:
        found = m.notes(a.space, view=_text(q, "view", "all"), query=_text(q, "query", ""),
                        limit=min(200, max(1, int(q.get("limit", 50)))), offset=max(0, int(q.get("offset", 0))))
        changed = m.outdated(a.space, [i.id for i in found if i.kind != "fact"])
        return [{**i.to_dict(), "changed": changed.get(i.id, [])} for i in found]

    def why(self, m: Memory, a: Access, q: dict[str, Any]) -> Any:
        found = m.why_held(a.space, _text(q, "id"))
        return asdict(found) if found else {}

    def intent(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        """Does the owner want something forgotten, an answer, or a note kept? One box takes all three."""
        text = _text(b, "text")
        return {"forget": forgetting.forget_intent(m, text), "asks": forgetting.is_question(m, text)}

    def learned(self, m: Memory, a: Access, _: dict[str, Any]) -> Any:
        """What the owner's decisions have taught, as the memories they were about."""
        taught = m.lessons(a.space) if m.mind else ()
        return {"on": m.mind is not None,
                "lessons": [{**m.get(a.space, x.id).to_dict(), "steers": x.yes} for x in reversed(taught)],
                "explained": [asdict(x) for x in m.explained(a.space)]}

    def correct(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return m.correct(a.space, _text(b, "id"), _text(b, "text")).to_dict()

    def teach(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        item = m.teach(a.space, _text(b, "id"), _text(b, "what"), _text(b, "value", ""))
        return {**item.to_dict(), "read": self.read(m, a, item.id), "unsure": m.unsure(a.space, item.id)}

    def unsure(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return m.unsure(a.space, _text(b, "id"))

    def confirm(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        m.confirm(a.space, _text(b, "id"), _text(b, "entity"), _text(b, "attribute"), _text(b, "value"))
        return {"read": self.read(m, a, _text(b, "id"))}

    @staticmethod
    def read(m: Memory, a: Access, item_id: str) -> list[dict[str, str]]:
        """The facts that were read from one memory and count now."""
        return [{"entity": f.entity, "attribute": f.attribute, "value": f.value} for f in m.read_from(a.space, item_id)]

    def erase_on(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return m.erase_on(a.space, _text(b, "id"), b.get("until")).to_dict()

    def history(self, m: Memory, a: Access, q: dict[str, Any]) -> Any:
        return [i.to_dict() for i in m.history(a.space, _text(q, "entity", "user"), _text(q, "attribute"))]

    def remember(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        origin = Origin(_text(b, "origin", "user" if a.role == "owner" else "agent"))
        if origin is Origin.USER and a.role != "owner":
            raise Denied("an agent cannot store text as the owner's own words")
        parents = b.get("parents", [])
        if not isinstance(parents, list) or not all(isinstance(p, str) for p in parents):
            raise ValueError("'parents' must be a list of memory ids")
        written = m.remember(
            a.space, _text(b, "text"), origin=origin, kind=_text(b, "kind", "note"), source=_text(b, "source", ""),
            session=self.session(a, b), speaker=_text(b, "speaker", "") if a.role == "owner" else "",
            at=b.get("at"), parents=parents)
        if b.get("until") is not None and a.role == "owner" and written.id and written.status != "duplicate":
            m.erase_on(a.space, written.id, b["until"])
        outdated: list[str] = []
        if self.chat and written.id and written.status == "active":
            try:
                outdated = llm.reconcile(m, a.space, written.id, self.chat)
                if origin is Origin.USER:
                    new = llm.learn(m, a.space, written.id, self.chat)
                    written.facts += [f["id"] for f in new if f["status"] == "active"]
                    written.contested += [f["id"] for f in new if f["status"] == "contested"]
            except (llm.ModelError, ValueError):
                pass  # the memory is saved; only the extra check is missing
        return {**asdict(written), "outdated": outdated,
                "read": self.read(m, a, written.id) if written.id and a.role == "owner" else []}

    def recall(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        budget = b.get("token_budget")
        return m.recall(a.space, _text(b, "query"), _number(b, "k", 8), purpose=_text(b, "purpose", "answer"),
                                  as_of=b.get("as_of"), session=self.session(a, b), since=b.get("since"), until=b.get("until"),
                                  origins=_ids(b, "origins"), kinds=_ids(b, "kinds"),
                                  token_budget=None if budget is None else _number(b, "token_budget", 0)).to_dict()

    def answer(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        if self.chat is None:
            raise ValueError("no language model is set up")
        r = llm.answer(m, a.space, _text(b, "query"), self.chat, session=self.session(a, b))
        return {"text": r.text, "grounded": r.grounded, "cited": r.cited, "problems": r.problems, "recall": r.recall.to_dict()}

    def derive(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        parents = b.get("parents")
        if not isinstance(parents, list) or not all(isinstance(p, str) for p in parents):
            raise ValueError("'parents' must be a list of memory ids")
        return asdict(m.derive(a.space, _text(b, "text"), parents, session=self.session(a, b)))

    def review(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        if not isinstance(b.get("approve"), bool):
            raise ValueError("'approve' must be true or false")
        return m.review(a.space, _text(b, "id"), b["approve"]).to_dict()

    def pin(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        if not isinstance(b.get("pinned"), bool):
            raise ValueError("'pinned' must be true or false")
        m.pin(a.space, _text(b, "id"), b["pinned"])
        return m.get(a.space, _text(b, "id")).to_dict()

    def forget(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        ids = b.get("ids", [])
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ValueError("'ids' must be a list of memory ids")
        everything = b.get("everything") is True
        if not (ids or everything or b.get("attribute") or b.get("contains") or b.get("source")):
            raise ValueError("say what to forget")
        return asdict(m.forget(a.space, ids, entity=_maybe(b, "entity"), attribute=_maybe(b, "attribute"),
                                         contains=_maybe(b, "contains"), source=_maybe(b, "source"), everything=everything))

    def verify(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        head = b.get("expected_head")
        if head is not None and not (isinstance(head, dict) and isinstance(head.get("seq"), int)
                                     and isinstance(head.get("hash"), str)):
            raise ValueError("'expected_head' must hold a number 'seq' and a text 'hash'")
        return asdict(m.verify(head))

    def rollback(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return m.rollback(a.space, _number(b, "to_seq", -1))

    def export(self, m: Memory, a: Access, _: dict[str, Any]) -> Any:
        return m.export(a.space)

    def export_part(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        """A copy to give away: some days only, or without some private topics."""
        since, until = (to_epoch(b[k]) if b.get(k) else None for k in ("since", "until"))
        out, left = apps.part(m, a.space, without=b.get("without", apps.PRIVATE), since=since, until=until)
        return {"copy": out, "left_out": left}

    def backup(self, m: Memory, a: Access, _: dict[str, Any]) -> Any:
        return backup.make(m, a.space)

    def restore(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return backup.restore(m, a.space, b.get("data"), mine=b.get("mine") is True)

    def undo(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return asdict(m.undo(a.space, _text(b, "id")))

    def observe(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return asdict(chat.observe(m, a.space, b.get("messages", []), session=_text(b, "session"), at=b.get("at")))

    def check(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return gate.check(m, a.space, _text(b, "tool"), b.get("arguments", {})).to_dict()

    def calls(self, m: Memory, a: Access, _: dict[str, Any]) -> Any:
        return gate.waiting(m, a.space)

    def decide(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        if not isinstance(b.get("approve"), bool):
            raise ValueError("'approve' must be true or false")
        gate.decide(m, a.space, _text(b, "id"), b["approve"])
        return {"ok": True}

    def plan(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return asdict(forgetting.plan(m, a.space, _text(b, "request"), self.chat))

    def cut(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        cuts = b.get("sentences")
        if not isinstance(cuts, dict) or not cuts or not all(
                isinstance(v, list) and all(isinstance(x, str) for x in v) for v in cuts.values()):
            raise ValueError("'sentences' must map memory ids to lists of sentences")
        return asdict(m.cut(a.space, cuts))

    def still_true(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return m.still_true(a.space, _text(b, "id")).to_dict()

    def load(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return imports.load(m, a.space, b.get("data"), origin=Origin(_text(b, "origin", "import")))

    def overview(self, m: Memory, a: Access, _: dict[str, Any]) -> Any:
        return upkeep.overview(m, a.space)

    def merge(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return upkeep.merge(m, a.space, _text(b, "keep"), _text(b, "drop"))

    def still_so(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        m.still_so(a.space, _text(b, "id"))
        return {"ok": True}

    def receipts(self, m: Memory, a: Access, q: dict[str, Any]) -> Any:
        return gate.receipts(m, a.space, min(500, max(1, _whole(q, "limit", 50))))

    def genuine(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        """Was this receipt, of an action or of an erase, made by this memory and left as it was?"""
        return {"genuine": m.check_receipt(b.get("receipt"), "receipt") or m.check_receipt(b.get("receipt"), "erase")}

    def brief(self, m: Memory, a: Access, q: dict[str, Any]) -> Any:
        return context.brief(m, a.space, words=_whole(q, "words", 300))

    def label(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        """What a memory is about, by the owner's word. Without 'topics' it only tells; with null it is judged again."""
        if "topics" not in b:
            return {"topics": sorted(apps.topics(m, m.get(a.space, _text(b, "id"))))}
        return {"topics": apps.label(m, a.space, _text(b, "id"), b.get("topics"))}

    def vouch(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return {"confirmed": m.vouch(a.space, _ids(b, "ids"))}

    def coming(self, m: Memory, a: Access, q: dict[str, Any]) -> Any:
        days = min(400, max(1, _whole(q, "days", 60)))
        return upcoming.as_dicts(upcoming.coming(m, a.space, days=days, minutes=_whole(q, "minutes", 0)))

    def done(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        m.set_done(a.space, _text(b, "id"), _text(b, "day"))
        return {"ok": True}

    def calendar(self, m: Memory, a: Access, q: dict[str, Any]) -> Any:
        """All of it, or with ``id`` only what one memory says."""
        found = upcoming.coming(m, a.space, days=400, minutes=_whole(q, "minutes", 0))
        wanted = [c for c in found if q.get("id") in (None, c.id) and q.get("day") in (None, c.day)]
        return {"ics": upcoming.calendar(wanted, m.clock()), "count": len(wanted)}

    def scan(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        """What the links in a text would tell an assistant. With ``links`` set, a text without such a link gives nothing."""
        text = _text(b, "text")
        found = links.check(m, text) if not b.get("links") or links.prompts_in(text) else []
        return [{**asdict(p), "bad": p.bad} for p in found]

    def preview(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        found = bring.preview(m, a.space, text=_text(b, "text", ""), data=b.get("data"), packed=_text(b, "packed", ""))
        return [asdict(e) for e in found]

    def keep(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        return bring.keep(m, a.space, b.get("entries"), _text(b, "source", ""), confirmed=b.get("confirmed") is True)

    def apps(self, m: Memory, a: Access, _: dict[str, Any]) -> Any:
        """The phone app has no server that an app could reach, and with one file for each person there is no shared list."""
        on = bool(self.tokens) and isinstance(self.source, Memory)
        return {"on": on, "topics": apps.PRIVATE, "apps": apps.listed(m, a.space) if on else []}

    def visits(self, m: Memory, a: Access, q: dict[str, Any]) -> Any:
        app_id = _text(q, "id")
        return {"visits": apps.visits(m, a.space, app_id), "written": apps.written(m, a.space, app_id)}

    def add_app(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        if not isinstance(self.source, Memory):
            raise ValueError("connected apps need one memory file, not one for each person")
        app, key = apps.add(m, a.space, _text(b, "name"), sees=b.get("sees", []), writes=b.get("writes") is not False)
        return {**asdict(app), "key": key}

    def change_app(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        for name in ("writes", "paused"):
            if name in b and not isinstance(b[name], bool):
                raise ValueError(f"'{name}' must be true or false")
        return asdict(apps.change(m, a.space, _text(b, "id"), sees=b.get("sees"), writes=b.get("writes"), paused=b.get("paused")))

    def remove_app(self, m: Memory, a: Access, b: dict[str, Any]) -> Any:
        apps.remove(m, a.space, _text(b, "id"))
        return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    api: Api
    protocol_version = "HTTP/1.1"
    timeout = 30

    def log_message(self, format: str, *args: Any) -> None:
        """Say nothing: addresses may hold private words."""

    def _send(self, status: int, data: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src data:; "
                         "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _json(self, status: int, value: Any) -> None:
        # Half a character, which JSON allows, has no place in UTF-8.
        self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8", "replace"), "application/json")

    def _refuse(self, status: int, message: str) -> None:
        self.close_connection = True  # the body may be unread
        self._json(status, {"error": message})

    def _handle(self) -> None:
        url = urlsplit(self.path)
        if self.command in ("GET", "HEAD") and url.path in PAGES:
            name, kind = PAGES[url.path]
            self._send(HTTPStatus.OK, (WEB / name).read_bytes(), kind)
            return
        method = "GET" if self.command == "HEAD" else self.command
        if (method, url.path) not in self.api.routes:
            self._refuse(HTTPStatus.NOT_FOUND, "there is nothing at this address")
            return
        access = self.api.access(self.headers.get("Authorization", ""))
        if access is None:
            self._refuse(HTTPStatus.UNAUTHORIZED, "a valid access token is needed")
            return
        body: Any = {k: v[-1] for k, v in parse_qs(url.query).items()}
        try:
            if method == "POST":
                size = int(self.headers.get("Content-Length", ""))
                if not 0 <= size <= (MAX_IMPORT if url.path in BIG and access.role == "owner" else MAX_BODY):
                    self._refuse(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "the request is too large")
                    return
                body = json.loads(self.rfile.read(size))
        except (ValueError, RecursionError) as e:
            self._refuse(HTTPStatus.BAD_REQUEST, str(e))
            return
        status, reply = self.api.respond(method, url.path, access, body)
        self.close_connection = self.close_connection or status != HTTPStatus.OK
        self._json(status, reply)

    do_GET = do_POST = do_HEAD = _handle


class Server(ThreadingHTTPServer):
    daemon_threads = True


def make_server(memory: Memory | MemoryPool, tokens: dict[str, Access], host: str = "127.0.0.1", port: int = 8765,
                chat: llm.Chat | None = None) -> Server:
    if not tokens or any(len(t) < 16 for t in tokens):
        raise ValueError("every access token must have at least 16 characters")
    handler = type("BoundHandler", (Handler,), {"api": Api(memory, tokens, chat)})
    return Server((host, port), handler)


def new_token() -> str:
    return secrets.token_urlsafe(24)
