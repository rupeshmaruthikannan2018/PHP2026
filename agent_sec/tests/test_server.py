"""The sidecar's doors: who may connect, and what counts as a yes."""

import asyncio

import aiohttp

from agentsec.confirm import Confirmer
from agentsec.server import Sidecar
from tests.helpers import HonestPlanner


async def _with_sidecar(tmp_path, body):
    from aiohttp import web

    sidecar = Sidecar(tmp_path, 0, planner=HonestPlanner())
    runner = web.AppRunner(sidecar.app())
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    sidecar.port = site._server.sockets[0].getsockname()[1]
    try:
        async with aiohttp.ClientSession() as http:
            await body(sidecar, http, f"http://127.0.0.1:{sidecar.port}")
    finally:
        await runner.cleanup()


def test_strangers_are_refused(tmp_path):
    async def body(sidecar, http, url):
        async with http.get(url + "/") as r:
            assert r.status == 200 and "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
        for headers in ({"Origin": "https://evil.test"}, {"Host": "evil.test"}):
            async with http.get(url + "/", headers=headers) as r:
                assert r.status == 403
        async with http.get(url + "/background.js") as r:
            assert r.status == 404
        async with http.post(url + "/api/confirm", json={"action_hash": "h"}) as r:
            assert r.status == 401
        async with http.ws_connect(url + "/ws") as ws:
            await ws.send_json({"type": "auth", "code": "wrong"})
            assert (await ws.receive()).type is aiohttp.WSMsgType.CLOSE and ws.close_code == 4401

    asyncio.run(_with_sidecar(tmp_path, body))


def test_confirmation_needs_an_explicit_yes_from_the_right_panel(tmp_path):
    question = dict(run_id="r", step_id="s", action_hash="h", action_description="Press Register", warnings=[])

    async def body(sidecar, http, url):
        confirmer = Confirmer(url + "/api/confirm", sidecar._confirm_key, 5)
        assert not await confirmer.ask(**question)  # no panel is open
        assert not await Confirmer(url + "/api/confirm", "wrong", 5).ask(**question)
        assert not await Confirmer("http://127.0.0.1:9/api/confirm", "", 5).ask(**question)

        async def panel():
            ws = await http.ws_connect(url + "/ws")
            await ws.send_json({"type": "auth", "code": sidecar.code})
            assert (await ws.receive_json())["type"] == "ready"
            return ws

        owner, other = await panel(), await panel()

        async def asked(reply):
            task = asyncio.create_task(confirmer.ask(**question))
            shown = await owner.receive_json()
            assert shown["type"] == "confirm" and shown["action_description"] == "Press Register"
            await reply(shown["id"])
            return await task

        # Make `owner` the panel of a run by asking for one that ends at once.
        await owner.send_json({"type": "start", "request": "drop CS-201", "browser": "none", "url": "http://127.0.0.1:9/"})
        while (await owner.receive_json())["type"] != "report":
            pass

        assert await asked(lambda i: owner.send_json({"type": "confirm_answer", "id": i, "approved": True}))
        assert not await asked(lambda i: owner.send_json({"type": "confirm_answer", "id": i, "approved": "yes"}))

        async def stranger_then_owner(i):
            await other.send_json({"type": "confirm_answer", "id": i, "approved": True})
            await asyncio.sleep(0.1)
            await owner.send_json({"type": "confirm_answer", "id": i, "approved": False})

        assert not await asked(stranger_then_owner)
        assert not await asked(lambda i: owner.close())  # closing the panel is a no

    asyncio.run(_with_sidecar(tmp_path, body))


def test_an_unfinished_action_is_reported_after_a_crash(tmp_path):
    from agentsec.journal import Journal

    Journal(tmp_path / "journal.jsonl").burn("run_1", "s1", "n", "h")

    async def body(sidecar, http, url):
        ws = await http.ws_connect(url + "/ws")
        await ws.send_json({"type": "auth", "code": sidecar.code})
        assert "outcome is unknown" in (await ws.receive_json())["notes"][0]

    asyncio.run(_with_sidecar(tmp_path, body))
    assert Journal(tmp_path / "journal.jsonl").unresolved() == []
