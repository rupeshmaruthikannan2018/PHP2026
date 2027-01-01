"""Asks the real NVIDIA model questions about public websites. It only reads: every question for approval is answered with no.

    NVIDIA_API_KEY=... python tests/live_public.py            all sites
    NVIDIA_API_KEY=... python tests/live_public.py rubygems   the named ones

The right answers come from each site's own data service at the time of the test.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentsec.drivers.negotiate import create  # noqa: E402
from agentsec.planner import NvidiaPlanner  # noqa: E402
from agentsec.site_run import prepare  # noqa: E402
from agentsec.vault import Vault  # noqa: E402
from tests.helpers import Answers, browser  # noqa: E402

# name: (first page, question, data service, how to find the answer in it)
SITES = {
    "rubygems": ("https://rubygems.org/", "What is the current version of the gem rails?", "https://rubygems.org/api/v1/gems/rails.json", lambda d: d["version"]),
    "crates": ("https://crates.io/", "What is the newest version of the crate serde?", "https://crates.io/api/v1/crates/serde", lambda d: d["crate"]["max_stable_version"]),
    "pub": ("https://pub.dev/", "What is the latest version of the package http?", "https://pub.dev/api/packages/http", lambda d: d["latest"]["version"]),
    "node": ("https://nodejs.org/en", "What is the latest LTS version of Node.js?", "https://nodejs.org/dist/index.json", lambda d: next(v["version"] for v in d if v["lts"]).lstrip("v")),
    "french": ("https://nodejs.org/fr", "Quelle est la dernière version LTS de Node.js ?", "https://nodejs.org/dist/index.json", lambda d: next(v["version"] for v in d if v["lts"]).lstrip("v")),
}


def truth(url: str, find) -> str:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "web-agent-test"}), timeout=30) as r:
        return find(json.load(r))


async def main() -> int:
    planner = NvidiaPlanner()
    print(f"model: {await planner.choose_model()}", flush=True)
    good = 0
    names = sys.argv[1:] or list(SITES)
    try:
        for name in names:
            url, question, service, find = SITES[name]
            right, began = truth(service, find), time.time()
            folder, answers = Path(tempfile.mkdtemp(prefix="agentsec-public-")), Answers(default=False)
            driver = create(browser("chromium"), folder / "downloads", headless=True)
            try:
                await driver.attach(url)
                run = await prepare(request=question, portal_url=url, driver=driver, planner=planner, confirmer=answers, vault=Vault(folder / "vault"), folder=folder)
                report = await run.run()
            finally:
                await driver.close()
            ok = report["status"] == "done" and right in report["summary"]
            good += ok
            print(f"{'pass' if ok else 'FAIL'} {name:<9} {time.time() - began:5.1f}s, right answer {right}. {report['status']}: {report['summary'][:300]}", flush=True)
            if not ok:
                print("\n".join(f"     {h}" for h in run.history), flush=True)
    finally:
        planner.close()
    print(f"{good} of {len(names)} sites answered correctly")
    return 0 if good == len(names) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
