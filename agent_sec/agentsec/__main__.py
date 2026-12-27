"""python -m agentsec serve | run | login | install-host"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
from pathlib import Path

from aiohttp import web

from .attach import open_driver
from .audit import AuditLog
from .drivers.base import DriverError
from .drivers.negotiate import available
from .native_host import install
from .planner import NvidiaPlanner, PlannerError
from .promptshield import PromptShield
from .site_run import start
from .server import Sidecar
from .settings import Settings
from .vault import Vault


class TerminalConfirmer:
    """Asks in the terminal. Only the full word yes approves."""

    async def ask(self, *, action_description: str, warnings: list[str], checks: list[str] = [], **_) -> bool:
        print(f"\nApprove this action?\n  {action_description}")
        for c in checks:
            print(f"  = {c}")
        for w in warnings:
            print(f"  ! {w}")
        reply = await asyncio.to_thread(input, 'Type "yes" to approve it once: ')
        return reply.strip().lower() == "yes"


def show(event: dict) -> None:
    if event["type"] == "step":
        e = event["entry"]
        name = (e.get("target_semantic") or {}).get("name", "")
        print(f"  {e['step']:<8} {e.get('action', ''):<8} {name[:40]:<40} {e['result']}" + (f"  ({'; '.join(e['reasons'])})" if e["reasons"] else ""))
    elif event["type"] == "note":
        print(f"  {event['text']}")


async def run_once(a: argparse.Namespace, folder: Path) -> int:
    planner = NvidiaPlanner()
    settings = Settings.load(folder)
    shield = PromptShield(settings.promptshield) if settings.promptshield else None
    print(f"Model: {await planner.choose_model()}")
    confirmer = TerminalConfirmer()
    driver = await open_driver(a.browser, a.url, folder / "downloads", confirmer, print, a.headless, log=AuditLog(folder / "audit" / "attach.jsonl", "attach"))
    try:
        driver.live = not a.headless
        run = start(request=a.request, portal_url=a.url, driver=driver, planner=planner, confirmer=confirmer, vault=Vault(folder / "vault"), folder=folder, on_event=show, portal_api=a.portal_api or settings.report_to, judge=shield)
        report = await run.run()
    finally:
        await driver.close()
        planner.close()
        if shield:
            shield.close()
    print(f"\n{report['status']}: {report['summary']}")
    if run.portal_note:
        print(run.portal_note)
    return 0 if report["status"] == "done" else 1


def main() -> int:
    p = argparse.ArgumentParser(prog="agentsec", description="Safe browser agent for college portals")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("serve", help="run the agent for the browser panel")
    s.add_argument("--port", type=int, default=8765)
    r = sub.add_parser("run", help="do one task from the terminal")
    r.add_argument("request")
    r.add_argument("--url", required=True, help="portal address")
    r.add_argument("--browser", default=available()[0].key, choices=[c.key for c in available()])
    for x in (s, r):
        x.add_argument("--headless", action="store_true", help="do not show the agent's browser window")
        x.add_argument("--portal-api", default="", help="also POST the report and audit log to this address (/api/report, /api/audit)")
    g = sub.add_parser("login", help="save a portal login in the vault")
    g.add_argument("url")
    h = sub.add_parser("install-host", help="let the extension start the agent and pair by itself")
    h.add_argument("--remove", action="store_true")
    a = p.parse_args()
    folder = Path(os.environ.get("AGENTSEC_HOME", Path.home() / ".agentsec"))

    if a.command == "login":
        user = input("User name: ")
        print(f"Saved for {Vault(folder / 'vault').store(a.url, user, getpass.getpass('Password: '))}")
        return 0
    if a.command == "install-host":
        changed = install(folder, a.remove)
        print(f"{'Removed from' if a.remove else 'Installed for'}: {', '.join(changed) or 'no browser'}")
        return 0
    if a.command == "run":
        try:
            return asyncio.run(run_once(a, folder))
        except (PlannerError, DriverError, ValueError) as e:
            print(f"Could not run: {e}", file=sys.stderr)
            return 2
    sidecar = Sidecar(folder, a.port, headless=a.headless, portal_api=a.portal_api)
    print(f"Agent is running. Panel in any browser: http://127.0.0.1:{a.port}/#code={sidecar.code}")
    print(f"Pairing code for the extension: {sidecar.code}")
    if not os.environ.get("NVIDIA_API_KEY"):
        print("NVIDIA_API_KEY is not set. Set it and restart before starting a run.")
    web.run_app(sidecar.app(), host="127.0.0.1", port=a.port, print=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
