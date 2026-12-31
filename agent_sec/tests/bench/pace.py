"""Stands between every agent and the model service, so that the service's rate limit hits none of them.

    python tests/bench/pace.py [PORT] [requests a minute]

Passes requests on unchanged (the key too, which it never stores), at most N a minute, and tries again when the service says 429, 502, 503 or 504.
"""
import asyncio
import collections
import json
import sys
import time

import aiohttp
from aiohttp import web

UP, port, rate = "https://integrate.api.nvidia.com", int((sys.argv + ["8990"])[1]), int((sys.argv + ["", "36"])[2] or 36)
sent, lock, count = collections.deque(), asyncio.Lock(), collections.Counter()


async def slot():
    async with lock:
        while len(sent) >= rate and time.time() - sent[0] < 60:
            await asyncio.sleep(max(0.05, 60 - (time.time() - sent[0])))
        while len(sent) >= rate:
            sent.popleft()
        sent.append(time.time())


async def pass_on(request):
    if request.path == "/count":
        return web.json_response(dict(count))
    body, headers = await request.read(), {k: v for k, v in request.headers.items() if k.lower() in ("authorization", "content-type", "accept")}
    start = time.time()
    for turn in range(8):
        await slot()
        waited, begun = time.time() - start, time.time()
        try:
            async with request.app["s"].request(request.method, UP + request.path_qs, data=body, headers=headers) as r:
                count[str(r.status)] += 1
                if r.status in (429, 502, 503, 504) and turn < 7:
                    await asyncio.sleep(5 + 5 * turn)
                    continue
                data = await r.read()
                try:
                    usage = json.loads(data).get("usage") or {}
                    count["tokens in"] += usage.get("prompt_tokens", 0)
                    count["tokens out"] += usage.get("completion_tokens", 0)
                except (ValueError, AttributeError):
                    pass
                count["seconds"] += round(time.time() - begun)
                count["waited"] += round(waited)
                return web.Response(body=data, status=r.status, content_type=r.content_type)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            count["broken"] += 1
            await asyncio.sleep(5)
    return web.json_response({"error": "the model service does not answer"}, status=503)


async def main():
    app = web.Application(client_max_size=64 << 20)
    app["s"] = aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=300))
    app.router.add_route("*", "/{x:.*}", pass_on)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    await asyncio.Event().wait()


asyncio.run(main())
