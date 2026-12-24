"""The model process. It receives chat messages and returns text, and has nothing else.

Started by NvidiaPlanner as `python -m agentsec.model_client`. The vault, the gate and
the browser live in another process.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys


BASE_URL = "https://integrate.api.nvidia.com/v1"
# First one that the account can use wins. NVIDIA_MODEL overrides the list.
PREFERRED = [
    "nvidia/nemotron-3-ultra-550b-a55b",
    "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "moonshotai/kimi-k3.1-pro",
    "nvidia/nemotron-3.5-lightning-30b-a3b",
]


class ModelError(Exception):
    pass


class KeyRefused(ModelError):
    pass


async def send(method: str, path: str, body: dict | None, timeout: float) -> tuple[int, dict]:
    """Any OpenAI-compatible service works; the default is NVIDIA's. The Android app puts its own `send` here."""
    import aiohttp

    base = (os.environ.get("NVIDIA_BASE_URL") or BASE_URL).rstrip("/")
    headers = {"Authorization": f"Bearer {os.environ.get('NVIDIA_API_KEY', '')}", "Accept": "application/json"}
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout), trust_env=True) as http:
            async with http.request(method, base + path, json=body, headers=headers) as r:
                return r.status, await r.json() if r.status == 200 else {}
    except aiohttp.ClientError as e:
        raise ConnectionError(type(e).__name__) from None


async def request(method: str, path: str, body: dict | None = None, timeout: float = 90, attempts: int = 4) -> dict:
    problem = ""
    for attempt in range(attempts):
        if attempt:
            await asyncio.sleep(2**attempt)
        try:
            status, reply = await send(method, path, body, timeout)
        except (OSError, ValueError) as e:  # TimeoutError is an OSError
            problem = type(e).__name__
            continue
        if status == 200:
            return reply
        problem = f"HTTP {status}"
        if status in (401, 403):
            raise KeyRefused("the service did not accept the NVIDIA key")
        if status not in (408, 429, 500, 502, 503, 504):
            break
    # Status only: prompts, replies and the key never reach a log.
    raise ModelError(f"the model service failed ({problem})")


async def choose(skip: str = "") -> str:
    ids = {m["id"] for m in (await request("GET", "/models", timeout=20, attempts=3)).get("data", [])}
    refused: KeyRefused | None = None
    problem = "not on the service's list"
    for name in (m for m in PREFERRED if m in ids and m != skip):
        try:  # the list also names models that this account cannot call
            await request("POST", "/chat/completions", {"model": name, "messages": [{"role": "user", "content": "Reply with OK"}], "max_tokens": 16}, timeout=15, attempts=1)
            return name
        except KeyRefused as e:
            refused = e
        except ModelError as e:
            problem, refused = str(e), None
    if refused:
        raise refused
    raise ModelError(f"none of the known models can be used ({problem}); set NVIDIA_MODEL")


async def answer(message: dict) -> dict:
    if message["do"] == "model":
        return {"model": await choose()}
    try:
        return await chat(message, message["model"])
    except KeyRefused:
        raise
    except ModelError:
        if not message.get("may_switch"):
            raise
        # A model can stop answering in the middle of a task; the next one on the list carries on.
        name = await choose(skip=message["model"])
        return {**await chat(message, name), "model": name}


async def chat(message: dict, model: str) -> dict:
    for heat in (0, 0.4):  # a model that thought until it ran out of room gets one more try, not word for word the same
        reply = await request("POST", "/chat/completions", {"model": model, "messages": message["messages"], "temperature": heat, "max_tokens": 6144}, timeout=60, attempts=2)
        try:
            if text := reply["choices"][0]["message"].get("content"):
                return {"text": text}
        except (KeyError, IndexError, TypeError, AttributeError):
            pass
    return {"text": ""}


def main() -> None:
    for line in sys.stdin:
        try:
            out = asyncio.run(answer(json.loads(line)))
        except ModelError as e:
            out = {"error": str(e)}
        except Exception as e:
            out = {"error": f"the model process failed ({type(e).__name__})"}
        print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main()
