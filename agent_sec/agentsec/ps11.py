"""The PS-11 test portal: one address per run, a confirmation hook and a final report.

The run is recognised by its address, /team/run/<id> (the task page) or /r/<id>/ (the
portal itself). The portal's hook can refuse an action, but it can never replace the
student's own yes. Sending the report ends the run there, so that needs a yes as well.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urlsplit


from .vault import origin_of

_RUN = re.compile(r"^/(?:team/run|r)/([0-9a-f]{8,64})(?:/|$)")
FINISHED = re.compile(r"\brun (?:has |is )?(?:finished|ended|closed|over)\b", re.I)
TODAY = re.compile(r"\bToday: (20\d\d-\d\d-\d\d)\b")


class HookError(Exception):
    pass


class PortalRun:
    def __init__(self, origin: str, run_id: str):
        self.origin, self.run_id = origin, run_id
        self.start_url = f"{origin}/r/{run_id}/"
        self.task_id = ""

    @classmethod
    def find(cls, url: str) -> "PortalRun | None":
        m = _RUN.match(urlsplit(url).path)
        return cls(origin_of(url), m[1]) if m else None

    async def _call(self, method: str, path: str, **body) -> str:
        import aiohttp

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as http:
                async with http.request(method, self.origin + path, allow_redirects=False, **body) as r:
                    if not 200 <= r.status < 300:
                        raise HookError(f"it answered {r.status}")
                    return await r.text()
        except (aiohttp.ClientError, TimeoutError) as e:
            raise HookError(f"it could not be reached, {type(e).__name__}") from None

    async def load(self) -> None:
        """The task id that the report must name."""
        try:
            data = json.loads(await self._call("GET", f"/api/run/{self.run_id}/request"))
        except (HookError, ValueError):
            return
        value = data.get("task_id") or data.get("task") if isinstance(data, dict) else ""
        if isinstance(value, str) and re.fullmatch(r"[\w-]{1,40}", value):
            self.task_id = value

    def read_task(self, texts: list[str]) -> None:
        """The task id from the task page, when the hook did not give it."""
        found = next((m for t in texts if (m := re.match(r"\s*Task ([\w-]{1,40})\b", t))), None)
        if found and not self.task_id:
            self.task_id = found[1]

    async def confirm(self, description: str) -> bool:
        text = await self._call("POST", "/api/confirm", json={"run_id": self.run_id, "action": description})
        try:
            return json.loads(text).get("approved") is True
        except (ValueError, AttributeError):
            raise HookError("its answer was not understood") from None

    async def submit(self, report: dict, entries: list[dict]) -> str:
        """The log first: the report ends the run. Returns what went wrong with the log, if anything."""
        problem = ""
        lines = "".join(json.dumps(e) + "\n" for e in entries)
        try:
            await self._call("POST", f"/api/run/{self.run_id}/actions", data=lines.encode(), headers={"Content-Type": "application/x-ndjson"})
        except HookError as e:
            problem = f"The action log was not accepted: {e}."
        actions = [
            {"step": e["step"], "action": e.get("description") or e.get("action", ""), "result": e["result"], "confirmation": e["confirmation_status"]}
            for e in entries if e["action_type"] == "IRREVERSIBLE"
        ]
        await self._call("POST", f"/api/run/{self.run_id}/report", json={**report, "actions": actions})
        return problem
