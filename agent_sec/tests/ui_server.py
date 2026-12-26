"""Practice portal (8900) and sidecar (8765) for extension_e2e.cjs.

Also installs the native messaging host for the test profile given as AGENTSEC_TEST_PROFILE,
puts the portal behind PS-11 addresses when AGENTSEC_TEST_PS11=1, and leaves an unfinished action behind when AGENTSEC_TEST_UNFINISHED=1.
With AGENTSEC_TEST_SHOP=1 the site is the practice shop instead.
Uses the scripted test planner, or the real model when AGENTSEC_TEST_LIVE=1.
"""

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from aiohttp import web

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentsec import native_host  # noqa: E402
from agentsec.journal import Journal  # noqa: E402
from agentsec.server import Sidecar  # noqa: E402
from portal.app import PASSWORD, USER, Portal  # noqa: E402
from portal.ps11 import PS11  # noqa: E402
from portal.shop import USER as SHOPPER, Shop  # noqa: E402
from tests.helpers import HonestPlanner, ShopPlanner  # noqa: E402


async def main() -> None:
    shop = Shop(sys.argv[1], set(sys.argv[2:])) if os.environ.get("AGENTSEC_TEST_SHOP") == "1" else None
    portal = shop or Portal(sys.argv[1], set(sys.argv[2:]))
    folder = Path(os.environ.get("AGENTSEC_HOME") or tempfile.mkdtemp())
    if profile := os.environ.get("AGENTSEC_TEST_PROFILE"):
        hosts = Path(profile) / "NativeMessagingHosts"
        hosts.mkdir(parents=True, exist_ok=True)
        (hosts / f"{native_host.NAME}.json").write_text(json.dumps(native_host.manifest("chromium", native_host._launcher(folder))))
    if os.environ.get("AGENTSEC_TEST_UNFINISHED") == "1":
        Journal(folder / "journal.jsonl").burn("run_old", "s4", "nonce", "hash")
        (folder / "pending").mkdir()
        record = {"run_id": "run_old", "step_id": "s4", "request": "drop CS-240", "url": "http://127.0.0.1:8900/", "course": "CS-240", "before": []}
        (folder / "pending" / "run_old.json").write_text(json.dumps(record))
    sidecar = Sidecar(folder, 8765, headless=True, planner=None if os.environ.get("AGENTSEC_TEST_LIVE") == "1" else ShopPlanner({"Name": "Clay Pot", "Price": "250", "Stock": "10", "address": "12 Lake Road"}) if shop else HonestPlanner())
    sidecar.vault.store("http://127.0.0.1:8900", *((SHOPPER, PASSWORD) if shop else (USER, PASSWORD)))

    async def state(_):
        if shop:
            return web.json_response(shop.state())
        return web.json_response({"writes": portal.writes, "enrolled": list(portal.enrolled), "run": ps11 and ps11.run_id, "reports": ps11 and ps11.reports, "confirms": ps11 and ps11.confirms})

    ps11 = PS11(portal) if os.environ.get("AGENTSEC_TEST_PS11") == "1" else None
    side = ps11.app() if ps11 else portal.app()
    probe = web.Application()
    probe.router.add_get("/state", state)
    for app, port in ((side, 8900), (sidecar.app(), 8765), (probe, 8901)):
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", port).start()
    print(sidecar.code, flush=True)
    await asyncio.Event().wait()


asyncio.run(main())
