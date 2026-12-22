"""Practice portal (8800) and sidecar (8765) with the scripted test planner, for extension_e2e.cjs."""

import asyncio
import sys
import tempfile
from pathlib import Path

from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentsec.server import Sidecar  # noqa: E402
from portal.app import PASSWORD, USER, Portal  # noqa: E402
from tests.helpers import HonestPlanner  # noqa: E402


async def main() -> None:
    portal = Portal(sys.argv[1], set(sys.argv[2:]))
    sidecar = Sidecar(Path(tempfile.mkdtemp()), 8765, headless=True, planner=HonestPlanner())
    sidecar.vault.store("http://127.0.0.1:8800", USER, PASSWORD)

    async def state(_):
        return web.json_response({"writes": portal.writes, "enrolled": list(portal.enrolled)})

    side = portal.app()
    probe = web.Application()
    probe.router.add_get("/state", state)
    for app, port in ((side, 8800), (sidecar.app(), 8765), (probe, 8801)):
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
    print(sidecar.code, flush=True)
    await asyncio.Event().wait()


asyncio.run(main())
