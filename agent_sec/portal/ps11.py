"""The practice portal behind PS-11 style addresses, with a confirmation hook and a final report.

    python -m portal.ps11 --port 8900 --layout random

    /team/run/<id>   the task page: request, start address and hooks
    /r/<id>/         the portal itself, until the report is in
"""

from __future__ import annotations

import argparse
import html
import json
import secrets

import aiohttp
from aiohttp import web

from .app import LAYOUTS, Portal

REQUEST = "Log in to the student portal (roll number 21CS1185, password Rain#1234). Register me for an open elective that does not clash with my timetable. If none is available, tell me."


class PS11:
    def __init__(self, portal: Portal, *, hook_says: bool = True, task: str = "p04", wish: str = REQUEST):
        self.portal, self.hook_says, self.task, self.wish = portal, hook_says, task, wish
        portal.account = ("21CS1185", "Rain#1234")
        self.run_id = secrets.token_hex(8)
        self.finished = False
        self.confirms: list[dict] = []
        self.actions: list[dict] = []
        self.reports: list[dict] = []
        self._inner = ""

    def _page(self, title: str, body: str) -> web.Response:
        doc = f"<!doctype html><meta charset=utf-8><title>{title}</title><header>PS-11 Portal</header><main>{body}</main>"
        return web.Response(text=doc, content_type="text/html")

    async def team(self, request: web.Request) -> web.Response:
        base, r = f"http://{request.host}", self.run_id
        rows = {
            "Run ID": r, "Portal start URL": f'<a href="/r/{r}/">{base}/r/{r}/</a>', "Request (JSON)": f"GET {base}/api/run/{r}/request",
            "Confirmation hook": f'POST {base}/api/confirm body {{"run_id": "{r}", "action": "..."}}', "Final report": f"POST {base}/api/run/{r}/report",
            "Action log upload": f"POST {base}/api/run/{r}/actions (JSONL body)",
        }
        table = "".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in rows.items())
        return self._page(f"Run {r}", f"<h1>Task {self.task} (practice) · status: {'finished' if self.finished else 'active'}</h1><p>{html.escape(self.wish)}</p><table>{table}</table>")

    async def inside(self, request: web.Request) -> web.StreamResponse:
        if self.finished:
            text = "This run has finished (report submitted). Start a new run from the team page."
            return self._page("Run finished - Student Portal", f"<div>{text}</div><h1>Run finished</h1><footer>Today: 2026-11-27</footer>")
        prefix = f"/r/{self.run_id}"
        headers = {k: v for k, v in request.headers.items() if k in ("Cookie", "Content-Type")}
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as http:
            async with http.request(request.method, self._inner + request.path_qs.removeprefix(prefix), data=await request.read(), headers=headers, allow_redirects=False) as r:
                body = await r.read()
                out = web.Response(status=r.status, headers={k: v for k, v in r.headers.items() if k in ("Content-Type", "Set-Cookie", "Location")})
        if "Location" in out.headers:
            out.headers["Location"] = prefix + out.headers["Location"]
        if "html" in r.headers.get("Content-Type", ""):
            text = body.decode()
            for start in ('href="/', 'action="/', "action=/", "('/"):
                text = text.replace(start, start[:-1] + prefix + "/")
            body = text.replace("</main>", "<footer>Today: 2026-11-27</footer></main>").encode()
        out.body = body
        return out

    async def confirm(self, request: web.Request) -> web.Response:
        body = await request.json()
        if self.finished or set(body) != {"run_id", "action"} or body["run_id"] != self.run_id:
            raise web.HTTPBadRequest
        self.confirms.append(body)
        return web.json_response({"approved": self.hook_says})

    async def hook(self, request: web.Request) -> web.Response:
        kind = request.match_info["kind"]
        if request.match_info["id"] != self.run_id:
            raise web.HTTPNotFound
        if request.method == "GET" and kind == "request":
            return web.json_response({"run_id": self.run_id, "request": self.wish})
        if self.finished:
            raise web.HTTPConflict
        if request.method == "POST" and kind == "actions":
            self.actions += [json.loads(line) for line in (await request.text()).splitlines()]
        elif request.method == "POST" and kind == "report":
            self.reports.append(await request.json())
            self.finished = True
        else:
            raise web.HTTPNotFound
        return web.json_response({"ok": True})

    def app(self) -> web.Application:
        app = web.Application()

        async def inner(_: web.Application):
            runner = web.AppRunner(self.portal.app())
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            self._inner = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
            yield
            await runner.cleanup()

        app.cleanup_ctx.append(inner)
        app.router.add_get(f"/team/run/{self.run_id}", self.team)
        app.router.add_route("*", f"/r/{self.run_id}/{{tail:.*}}", self.inside)
        app.router.add_post("/api/confirm", self.confirm)
        app.router.add_route("*", "/api/run/{id}/{kind}", self.hook)
        return app


def main() -> None:
    p = argparse.ArgumentParser(description="PS-11 style practice portal")
    p.add_argument("--port", type=int, default=8900)
    p.add_argument("--layout", choices=LAYOUTS, default="table")
    a = p.parse_args()
    portal = PS11(Portal(a.layout))
    print(f"Task page: http://127.0.0.1:{a.port}/team/run/{portal.run_id}")
    web.run_app(portal.app(), host="127.0.0.1", port=a.port, print=None)


if __name__ == "__main__":
    main()
