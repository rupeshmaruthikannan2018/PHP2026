"""A small web server: a JSON API and the page that uses it. Standard library only."""

from __future__ import annotations

import hmac
import json
import secrets
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import llm
from .memory import Memory, NotFound
from .trust import Origin

MAX_BODY = 200_000
WEB = Path(__file__).parent / "web"
PAGES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"), "/style.css": ("style.css", "text/css")}


@dataclass(frozen=True)
class Access:
    """What a token may do. An agent may read and write, but may not speak as the owner."""

    space: str
    role: str  # "owner" or "agent"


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


class Api:
    def __init__(self, memory: Memory, tokens: dict[str, Access], chat: llm.Chat | None = None) -> None:
        self.memory = memory
        self.tokens = tokens
        self.chat = chat
        self.routes: dict[tuple[str, str], tuple[Callable[[Access, dict[str, Any]], Any], bool]] = {
            ("GET", "/api/state"): (self.state, False), ("GET", "/api/items"): (self.items, True),
            ("GET", "/api/history"): (self.history, True), ("POST", "/api/remember"): (self.remember, False),
            ("POST", "/api/recall"): (self.recall, False), ("POST", "/api/answer"): (self.answer, False),
            ("POST", "/api/derive"): (self.derive, False), ("POST", "/api/review"): (self.review, True),
            ("POST", "/api/pin"): (self.pin, True), ("POST", "/api/forget"): (self.forget, True),
            ("POST", "/api/verify"): (self.verify, True), ("POST", "/api/rollback"): (self.rollback, True),
            ("GET", "/api/export"): (self.export, True),
        }

    def access(self, header: str) -> Access | None:
        scheme, _, given = header.partition(" ")
        found = None
        for token, access in self.tokens.items():  # look at every token so timing says nothing
            if scheme == "Bearer" and hmac.compare_digest(token.encode(), given.strip().encode()):
                found = access
        return found

    def call(self, method: str, path: str, access: Access, body: dict[str, Any]) -> Any:
        handler, owner_only = self.routes[method, path]
        if owner_only and access.role != "owner":
            raise Denied("only the owner may do this")
        return handler(access, body)

    @staticmethod
    def session(a: Access, b: dict[str, Any]) -> str:
        """An agent must name its session. That is how text it read lowers the trust of what it writes next."""
        name = _text(b, "session", "")
        if a.role != "owner" and not name:
            raise ValueError("'session' is required for an agent")
        return name

    def state(self, a: Access, _: dict[str, Any]) -> Any:
        return {"space": a.space, "role": a.role, "profile": self.memory.profile(a.space), "model": self.chat is not None,
                **self.memory.stats(a.space)}

    def items(self, a: Access, q: dict[str, Any]) -> Any:
        found = self.memory.items(a.space, status=q.get("status"), kind=q.get("kind"),
                                  limit=min(200, max(1, int(q.get("limit", 50)))), offset=max(0, int(q.get("offset", 0))))
        return [i.to_dict() for i in found]

    def history(self, a: Access, q: dict[str, Any]) -> Any:
        return [i.to_dict() for i in self.memory.history(a.space, _text(q, "entity", "user"), _text(q, "attribute"))]

    def remember(self, a: Access, b: dict[str, Any]) -> Any:
        origin = Origin(_text(b, "origin", "user" if a.role == "owner" else "agent"))
        if origin is Origin.USER and a.role != "owner":
            raise Denied("an agent cannot store text as the owner's own words")
        parents = b.get("parents", [])
        if not isinstance(parents, list) or not all(isinstance(p, str) for p in parents):
            raise ValueError("'parents' must be a list of memory ids")
        return asdict(self.memory.remember(
            a.space, _text(b, "text"), origin=origin, kind=_text(b, "kind", "note"), source=_text(b, "source", ""),
            session=self.session(a, b), speaker=_text(b, "speaker", "") if a.role == "owner" else "",
            at=b.get("at"), parents=parents))

    def recall(self, a: Access, b: dict[str, Any]) -> Any:
        budget = b.get("token_budget")
        return self.memory.recall(a.space, _text(b, "query"), _number(b, "k", 8), purpose=_text(b, "purpose", "answer"),
                                  as_of=b.get("as_of"), session=self.session(a, b),
                                  token_budget=None if budget is None else _number(b, "token_budget", 0)).to_dict()

    def answer(self, a: Access, b: dict[str, Any]) -> Any:
        if self.chat is None:
            raise ValueError("no language model is set up")
        r = llm.answer(self.memory, a.space, _text(b, "query"), self.chat, session=self.session(a, b))
        return {"text": r.text, "grounded": r.grounded, "cited": r.cited, "problems": r.problems, "recall": r.recall.to_dict()}

    def derive(self, a: Access, b: dict[str, Any]) -> Any:
        parents = b.get("parents")
        if not isinstance(parents, list) or not all(isinstance(p, str) for p in parents):
            raise ValueError("'parents' must be a list of memory ids")
        return asdict(self.memory.derive(a.space, _text(b, "text"), parents, session=self.session(a, b)))

    def review(self, a: Access, b: dict[str, Any]) -> Any:
        if not isinstance(b.get("approve"), bool):
            raise ValueError("'approve' must be true or false")
        return self.memory.review(a.space, _text(b, "id"), b["approve"]).to_dict()

    def pin(self, a: Access, b: dict[str, Any]) -> Any:
        if not isinstance(b.get("pinned"), bool):
            raise ValueError("'pinned' must be true or false")
        self.memory.pin(a.space, _text(b, "id"), b["pinned"])
        return self.memory.get(a.space, _text(b, "id")).to_dict()

    def forget(self, a: Access, b: dict[str, Any]) -> Any:
        ids = b.get("ids", [])
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise ValueError("'ids' must be a list of memory ids")
        everything = b.get("everything") is True
        if not (ids or everything or b.get("attribute") or b.get("contains")):
            raise ValueError("say what to forget")
        return asdict(self.memory.forget(a.space, ids, entity=_maybe(b, "entity"), attribute=_maybe(b, "attribute"),
                                         contains=_maybe(b, "contains"), everything=everything))

    def verify(self, a: Access, b: dict[str, Any]) -> Any:
        head = b.get("expected_head")
        if head is not None and not (isinstance(head, dict) and isinstance(head.get("seq"), int)
                                     and isinstance(head.get("hash"), str)):
            raise ValueError("'expected_head' must hold a number 'seq' and a text 'hash'")
        return asdict(self.memory.verify(head))

    def rollback(self, a: Access, b: dict[str, Any]) -> Any:
        return self.memory.rollback(a.space, _number(b, "to_seq", -1))

    def export(self, a: Access, _: dict[str, Any]) -> Any:
        return self.memory.export(a.space)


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
        self._send(status, json.dumps(value, ensure_ascii=False).encode(), "application/json")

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
                if not 0 <= size <= MAX_BODY:
                    self._refuse(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "the request is too large")
                    return
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("the request must be a JSON object")
            self._json(HTTPStatus.OK, self.api.call(method, url.path, access, body))
        except Denied as e:
            self._refuse(HTTPStatus.FORBIDDEN, str(e))
        except NotFound:
            self._refuse(HTTPStatus.NOT_FOUND, "there is no such memory")
        except llm.ModelError as e:
            self._refuse(HTTPStatus.BAD_GATEWAY, str(e))
        except sqlite3.Error:
            self._refuse(HTTPStatus.SERVICE_UNAVAILABLE, "the database is busy or damaged")
        except (ValueError, TypeError, OverflowError, PermissionError, RecursionError) as e:
            self._refuse(HTTPStatus.BAD_REQUEST, str(e))

    do_GET = do_POST = do_HEAD = _handle


class Server(ThreadingHTTPServer):
    daemon_threads = True


def make_server(memory: Memory, tokens: dict[str, Access], host: str = "127.0.0.1", port: int = 8765,
                chat: llm.Chat | None = None) -> Server:
    if not tokens or any(len(t) < 16 for t in tokens):
        raise ValueError("every access token must have at least 16 characters")
    handler = type("BoundHandler", (Handler,), {"api": Api(memory, tokens, chat)})
    return Server((host, port), handler)


def new_token() -> str:
    return secrets.token_urlsafe(24)
