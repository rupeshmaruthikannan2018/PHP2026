"""JSON-RPC over a WebSocket, as spoken by both CDP and WebDriver BiDi."""

from __future__ import annotations

import asyncio
import itertools
import json
from typing import Awaitable, Callable

import aiohttp

from .base import DriverError


class Rpc:
    def __init__(self, on_event: Callable[[dict], Awaitable[None]]):
        self._on_event = on_event
        self._ids = itertools.count(1)
        self._waiting: dict[int, asyncio.Future] = {}
        self._tasks: set[asyncio.Task] = set()
        self._http: aiohttp.ClientSession | None = None

    async def connect(self, url: str) -> None:
        self._http = aiohttp.ClientSession()
        try:
            self._ws = await self._http.ws_connect(url, max_msg_size=0)
        except aiohttp.ClientError as e:
            await self._http.close()
            raise DriverError(f"could not connect to the browser: {e}") from None
        self._reader = asyncio.create_task(self._read())

    async def _read(self) -> None:
        async for msg in self._ws:
            if msg.type is not aiohttp.WSMsgType.TEXT:
                continue
            data = json.loads(msg.data)
            waiter = self._waiting.pop(data.get("id"), None) if data.get("id") is not None else None
            if waiter:
                if not waiter.done():
                    waiter.set_result(data)
            elif "method" in data:
                task = asyncio.create_task(self._event(data))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
        for waiter in self._waiting.values():
            if not waiter.done():
                waiter.set_result({"error": "the browser closed the connection"})

    async def _event(self, data: dict) -> None:
        try:
            await self._on_event(data)
        except DriverError:
            pass  # the request or tab is already gone

    async def send(self, method: str, params: dict | None = None, timeout: float = 30, **extra) -> dict:
        if self._ws.closed:
            raise DriverError("the browser is not connected")
        n = next(self._ids)
        waiter = self._waiting[n] = asyncio.get_running_loop().create_future()
        try:
            await self._ws.send_str(json.dumps({"id": n, "method": method, "params": params or {}, **extra}))
            data = await asyncio.wait_for(waiter, timeout)
        except (TimeoutError, ConnectionError):
            raise DriverError(f"{method} got no answer") from None
        finally:
            self._waiting.pop(n, None)
        if data.get("error"):
            error = data["error"]
            detail = error.get("message") if isinstance(error, dict) else data.get("message") or error
            raise DriverError(f"{method}: {detail}")
        return data.get("result", {})

    async def close(self) -> None:
        if self._http is not None and not self._http.closed:
            await self._ws.close()
            self._reader.cancel()
            await self._http.close()
