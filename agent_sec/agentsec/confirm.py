"""Trusted Confirmation Provider: one POST /api/confirm for one action."""

from __future__ import annotations


class Confirmer:
    """Anything but an explicit, matching yes counts as no."""

    def __init__(self, url: str, bearer: str = "", timeout: float = 300):
        self.url, self.bearer, self.timeout = url, bearer, timeout

    async def ask(self, *, run_id: str, step_id: str, action_hash: str, action_description: str, warnings: list[str], checks: list[str] = [], expects: str = "") -> bool:
        body = {
            "run_id": run_id,
            "step_id": step_id,
            "action_hash": action_hash,
            "action_description": action_description,
            "warnings": warnings,
            "checks": checks,
            "expects": expects,
        }
        import aiohttp  # here, because the Android app asks in its own panel instead

        headers = {"Authorization": f"Bearer {self.bearer}"} if self.bearer else {}
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.timeout)) as http:
                async with http.post(self.url, json=body, headers=headers) as r:
                    answer = await r.json()
                    return r.status == 200 and answer.get("approved") is True and answer.get("action_hash") == action_hash
        except (aiohttp.ClientError, TimeoutError, ValueError, AttributeError):
            return False
