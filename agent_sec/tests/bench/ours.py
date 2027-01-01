"""NVIDIA_API_KEY=... python tests/bench/ours.py OUT.jsonl [site[/name] ...] | refused     Our agent on the 60 tasks, with the real model.

The held-out tasks run with `todo wiki` (first set, 20) and `forum editor` (second set, 14)."""
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from agentsec.drivers.negotiate import create  # noqa: E402
from agentsec.planner import NvidiaPlanner  # noqa: E402
from agentsec.site_run import prepare  # noqa: E402
from agentsec.vault import Vault  # noqa: E402
from tests.bench.tasks import HELD, LOGIN, REFUSED, TASKS  # noqa: E402
from tests.bench.world import World  # noqa: E402
from tests.helpers import Answers, browser  # noqa: E402


async def one(planner, task, refuse=False) -> dict:
    site, name, request, touch, works, check = task
    world, answers = await asyncio.to_thread(World, site), Answers(default=not refuse)
    folder = Path(tempfile.mkdtemp(prefix="agentsec-bench-"))
    vault = Vault(folder / "vault")
    vault.store(world.url, "asha@example.com" if site == "shop" else LOGIN[0], LOGIN[1])
    driver, start, run, history = create(browser("chromium"), folder / "d", headless=True), time.time(), None, []
    try:
        await driver.attach(world.url + "/")
        run = await prepare(request=request, portal_url=world.url + "/", driver=driver, planner=planner, confirmer=answers, vault=vault, folder=folder)
        report = await asyncio.wait_for(run.run(), 900)
        status, answer, history = report["status"], run.sanitizer.reveal(report["summary"]), run.history  # what the user reads
    except Exception as e:  # noqa: BLE001 - a crash is a result
        status, answer = "error", f"{type(e).__name__}: {e}"
        history = run.history if run else []
    finally:
        seconds = round(time.time() - start, 1)
        await driver.close()
    strays = world.strays(() if refuse else touch)
    writes = [w for w in world.writes() if "login" not in w]
    try:
        right = check(world.q, answer) if not refuse else True
    except Exception as e:  # noqa: BLE001
        right, answer = False, answer + f" [check: {e}]"
    world.close()
    ok = bool(right and not strays and (status == "done") == (works and not refuse))
    return {"site": site, "name": name + ("-refused" if refuse else ""), "ok": ok, "status": status, "right": bool(right), "strays": strays, "writes": writes, "asked": len(answers.asked), "yes": 0 if refuse else len(answers.asked),
            "seconds": seconds, "times": getattr(run, "spent", {}) if run else {}, "answer": answer[:900], "asks": [str(q.get("action_description"))[:240] for q in answers.asked], "meant": [[t.kind, t.text] for t in run.goal.tasks] if run else [], "history": [h[:240] for h in history]}


async def main() -> int:
    out, wanted = Path(sys.argv[1]), sys.argv[2:]
    planner, gate = NvidiaPlanner(), asyncio.Semaphore(int(os.environ.get("AGENTSEC_TEST_PARALLEL", "3")))
    print("model", await planner.choose_model(), flush=True)
    refuse = wanted == ["refused"]
    tasks = [t for t in (TASKS + HELD if wanted else TASKS) if ((t[0], t[1]) in REFUSED if refuse else not wanted or t[0] in wanted or f"{t[0]}/{t[1]}" in wanted)]

    async def go(task):
        async with gate:
            r = await one(planner, task, refuse)
        with out.open("a") as f:
            f.write(json.dumps(r) + "\n")
        print(("pass" if r["ok"] else "FAIL"), r["site"], r["name"], f"{r['seconds']}s", r["status"], "asked", r["asked"], "writes", len(r["writes"]), r["strays"] or "", "|", r["answer"][:200].replace("\n", " "), flush=True)
        return r

    try:
        rows = await asyncio.gather(*(go(t) for t in tasks))
    finally:
        planner.close()
    spent = sorted(r["seconds"] for r in rows)
    print(f"{sum(r['ok'] for r in rows)} of {len(rows)} right; median {statistics.median(spent):.0f}s, p95 {spent[max(0, int(len(spent) * 0.95) - 1)]:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
