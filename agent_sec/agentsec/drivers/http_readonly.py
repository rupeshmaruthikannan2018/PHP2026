"""Read-only fallback without a browser. It can look and download, never act.

It sees only inline styles, so text hidden by a stylesheet is not recognised as
hidden here. Instruction stripping still applies to all of it.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import aiohttp

from .. import attachments
from ..gate import AuthorizedStep, Token
from ..models import Attachment, Element, Observation, Table
from ..vault import Vault, origin_of
from .base import Driver, DriverError

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_BLOCK = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "main", "aside", "header", "footer", "body", "td", "th", "dd", "dt", "form", "blockquote", "pre"}
_HEAD = {"h1", "h2", "h3", "h4", "h5", "h6"}
_HIDDEN = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0\d*)?\s*(?:;|$)|font-size\s*:\s*[0-3](?:\.\d+)?px|(?:left|top)\s*:\s*-\d{3,}px|text-indent\s*:\s*-\d{3,}px", re.I)


class Node:
    def __init__(self, tag: str, attrs: dict[str, str], parent: "Node | None"):
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.children: list[Node | str] = []
        self.hidden = bool(
            (parent and parent.hidden) or "hidden" in attrs or attrs.get("aria-hidden") == "true" or _HIDDEN.search(attrs.get("style", ""))
        )

    def walk(self):
        yield self
        for c in self.children:
            if isinstance(c, Node):
                yield from c.walk()

    def text(self, skip: "Node | None" = None) -> str:
        parts = []
        for c in self.children:
            if isinstance(c, str):
                parts.append("" if self.hidden else c)
            elif c is not skip and c.tag not in ("script", "style", "select", "textarea", "template"):
                parts.append(f" {c.text(skip)} ")
        return " ".join("".join(parts).split())

    def up(self, *tags: str) -> "Node | None":
        n = self.parent
        while n and n.tag not in tags:
            n = n.parent
        return n


class _Tree(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.root = self.here = Node("root", {}, None)

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: v or "" for k, v in attrs}, self.here)
        self.here.children.append(node)
        if tag not in _VOID:
            self.here = node

    def handle_endtag(self, tag):
        n = self.here
        while n and n.tag != tag:
            n = n.parent
        if n and n.parent:
            self.here = n.parent

    def handle_data(self, data):
        self.here.children.append(data)


def extract(html: str, url: str, status: int) -> tuple[Observation, Node]:
    tree = _Tree()
    tree.feed(html)
    nodes = list(tree.root.walk())
    labels = {n.attrs["for"]: n.text() for n in nodes if n.tag == "label" and "for" in n.attrs}
    forms = [n for n in nodes if n.tag == "form"]

    def scope(n: Node) -> str:
        p = n.parent
        while p:
            if p.tag == "tr":
                text = " | ".join(t for c in p.children if isinstance(c, Node) and (t := c.text(n)))
            elif p.tag in ("li", "article"):
                text = p.text(n)
            elif p.tag in ("section", "form", "fieldset", "div"):
                head = next((h for h in p.walk() if h.tag in _HEAD | {"legend"}), None)
                text = head.text() if head else ""
            else:
                text = ""
            if text:
                return text[:240]
            p = p.parent
        return ""

    elements = []
    for n in nodes:
        a, kind = n.attrs, n.attrs.get("type", "text").lower()
        if n.tag == "a" and a.get("href"):
            role, name = "link", n.text()
        elif n.tag == "button" or (n.tag == "input" and kind in ("submit", "button")):
            role, name = "button", n.text() or a.get("value", "")
        elif n.tag == "input" and kind != "hidden":
            role, name = (kind if kind in ("checkbox", "radio") else "textbox"), ""
        elif n.tag in ("select", "textarea"):
            role, name = ("combobox" if n.tag == "select" else "textbox"), ""
        else:
            continue
        if not name:
            wrap = n.up("label")
            name = labels.get(a.get("id", ""), "") or (wrap.text(n) if wrap else "") or a.get("aria-label", "") or a.get("placeholder", "")
        href = urljoin(url, a["href"]) if n.tag == "a" else ""
        form = n.up("form")
        elements.append(
            Element(
                role=role, name=name[:200], scope=scope(n),
                state="hidden" if n.hidden else "disabled" if "disabled" in a else "visible",
                value=a.get("value") if n.tag == "input" and kind not in ("password", "submit", "button") else None,
                options=[o.text() for o in n.walk() if o.tag == "option"], href=href, input_type=kind if n.tag == "input" else "",
                submits=(form.attrs.get("method", "get").lower() if form and role == "button" else ""),
                attachment=bool(href) and origin_of_or_none(href) == origin_of(url) and ("download" in a or bool(re.search(r"\.(pdf|txt|csv)$", urlsplit(href).path, re.I))),
                form=str(forms.index(form) + 1) if form else "",
            )
        )

    tables, cards, heading = [], {}, ""
    for n in nodes:
        if n.hidden:
            continue
        if n.tag in _HEAD and not n.up("article", "li"):
            heading = n.text()
        elif n.tag == "table":
            rows = [[c for c in r.children if isinstance(c, Node) and c.tag in ("td", "th")] for r in n.walk() if r.tag == "tr" and not r.hidden]
            if not rows:
                continue
            head = any(c.tag == "th" for c in rows[0])
            caption = next((c.text() for c in n.walk() if c.tag == "caption"), heading)
            tables.append(Table(title=caption, headers=[c.text() for c in rows[0]] if head else [f"column {i + 1}" for i in range(len(rows[0]))], rows=[[c.text() for c in r] for r in rows[head:]]))
        elif n.tag == "dl":
            record, key = {}, ""
            for c in n.walk():
                if c.tag == "dt":
                    key = c.text()
                elif c.tag == "dd" and key:
                    record[key] = c.text()
            card = n.up("article", "li") or n
            cards.setdefault(id(card.parent), (heading, []))[1].append(record)
    for title, records in cards.values():
        headers = list(dict.fromkeys(k for r in records for k in r))
        tables.append(Table(title=title, headers=headers, rows=[[r.get(h, "") for h in headers] for r in records]))

    blocks: dict[int, list[str]] = {}
    hidden = []
    for n in nodes:
        if n.tag in ("script", "style", "title", "template", "option", "textarea"):
            continue
        own = "".join(c for c in n.children if isinstance(c, str)).strip()
        if not own:
            continue
        if n.hidden:
            hidden.append(" ".join(own.split()))
        elif not n.up("table", "dl"):
            block = n if n.tag in _BLOCK else n.up(*_BLOCK) or n
            blocks.setdefault(id(block), [block.text()])
    title = next((n.text() for n in nodes if n.tag == "title"), "")
    passwords = [e for e in elements if e.input_type == "password" and e.state == "visible"]
    obs = Observation(
        url=url, origin=origin_of(url), title=title, status=status, elements=elements, tables=tables,
        text_blocks=[b[0] for b in blocks.values() if b[0]], hidden_content=hidden, login_required=len(passwords) == 1,
    )
    return obs, tree.root


def origin_of_or_none(url: str) -> str:
    try:
        return origin_of(url)
    except ValueError:
        return ""


class HTTPReadOnlyDriver(Driver):
    protocol = "http-readonly"
    browser = "none"
    firewall = True
    can_act = False

    def __init__(self, downloads: Path, shared: "HTTPReadOnlyDriver | None" = None):
        super().__init__()
        self.downloads = downloads
        self.profile = "memory"
        self._owner = shared is None
        self.http = shared.http if shared else None
        self._last: tuple[str, int, str] | None = None

    async def start(self) -> None:
        self.http = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True), timeout=aiohttp.ClientTimeout(total=30))

    async def _get(self, url: str, data: dict | None = None) -> tuple[str, int, bytes, str]:
        assert self.http is not None
        try:
            for _ in range(6):
                if origin_of(url) != self.origin:
                    raise DriverError("that address is outside the portal")
                async with self.http.request("POST" if data else "GET", url, data=data, allow_redirects=False) as r:
                    if r.status in (301, 302, 303, 307, 308):
                        url, data = urljoin(url, r.headers.get("Location", "")), None
                        continue
                    body = await r.content.read(attachments.MAX_BYTES + 1)
                    return url, r.status, body, r.headers.get("Content-Type", "")
        except (aiohttp.ClientError, TimeoutError, ValueError) as e:
            raise DriverError(f"the portal did not answer ({type(e).__name__})") from None
        raise DriverError("too many redirects")

    async def goto(self, url: str) -> None:
        at, status, body, _ = await self._get(url)
        self._last = (at, status, body.decode("utf-8", "replace"))

    async def snapshot(self) -> Observation:
        assert self._last is not None
        url, status, html = self._last
        obs, _ = extract(html, url, status)
        for e in [e for e in obs.elements if e.attachment and e.state == "visible"][:3]:
            _, code, data, kind = await self._get(e.href)
            name = urlsplit(e.href).path.rsplit("/", 1)[-1]
            obs.attachments.append(attachments.parse(name, data, kind) if code == 200 else Attachment(name=name, text="", error=f"http_{code}"))
        return obs

    async def inspect(self, target: Element) -> dict:
        raise DriverError("the read-only driver cannot act")

    async def execute_read_only(self, action: str, target: Element | None, value: str | None) -> str:
        if action == "observe" or target is None:
            return "ok"
        if action != "click" or target.role != "link":
            raise DriverError("the read-only driver can only follow links")
        if target.attachment:
            _, status, data, _ = await self._get(target.href)
            if status != 200:
                raise DriverError(f"download failed: http_{status}")
            name = re.sub(r"[^\w.\-]", "_", urlsplit(target.href).path.rsplit("/", 1)[-1]).strip(".") or "download"
            self.downloads.mkdir(parents=True, exist_ok=True)
            (self.downloads / name).write_bytes(data)
            return f"saved:{name}"
        await self.goto(target.href)
        return "ok"

    async def execute_irreversible(self, step: AuthorizedStep, target: Element, token: Token | None) -> None:
        raise PermissionError("the read-only driver never performs irreversible actions")

    async def _send(self, target: Element) -> None:
        raise PermissionError("the read-only driver never performs irreversible actions")

    async def reauthenticate(self, vault: Vault, handle: str) -> bool:
        await self.goto(self.portal_url)
        assert self._last is not None
        url, status, html = self._last
        obs, root = extract(html, url, status)
        if not obs.login_required:
            return status not in (401, 440)
        password = next(n for n in root.walk() if n.tag == "input" and n.attrs.get("type") == "password")
        form = password.up("form")
        if form is None:
            raise DriverError("no sign-in form was found")
        action = urljoin(url, form.attrs.get("action", ""))
        if origin_of(action) != self.origin:
            raise DriverError("the sign-in form posts to another site")
        inputs = [n for n in form.walk() if n.tag == "input" and n.attrs.get("name")]
        users = [n for n in inputs[: inputs.index(password)] if n.attrs.get("type", "text") in ("text", "email", "tel", "number")]
        if not users:
            raise DriverError("no sign-in form was found")
        name, secret = vault.reveal(handle, origin_of(url))
        data = {n.attrs["name"]: n.attrs.get("value", "") for n in inputs if n.attrs.get("type") == "hidden"}
        data |= {users[-1].attrs["name"]: name, password.attrs["name"]: secret}
        at, status, body, _ = await self._get(action, data)
        self._last = (at, status, body.decode("utf-8", "replace"))
        return not extract(self._last[2], at, status)[0].login_required

    async def verifier_view(self) -> "HTTPReadOnlyDriver":
        view = HTTPReadOnlyDriver(self.downloads, shared=self)
        view.portal_url, view.origin, view.base = self.portal_url, self.origin, self.base
        return view

    async def close(self) -> None:
        if self._owner and self.http is not None:
            await self.http.close()
