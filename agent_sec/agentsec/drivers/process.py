"""Starts a browser in a fresh, throwaway profile and removes it afterwards."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

from .base import DriverError


class BrowserProcess:
    def __init__(self) -> None:
        self.profile = Path(tempfile.mkdtemp(prefix="agentsec-profile-"))
        self.proc: asyncio.subprocess.Process | None = None

    async def launch(self, *args: str, env: dict[str, str] | None = None) -> None:
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                env={**os.environ, **(env or {})},
            )
        except OSError as e:
            raise DriverError(f"the browser could not be started: {e}") from None

    async def wait_for(self, probe, timeout: float = 30):
        for _ in range(int(timeout / 0.1)):
            if self.proc and self.proc.returncode is not None:
                raise DriverError(f"the browser closed while starting (code {self.proc.returncode})")
            value = await probe()
            if value:
                return value
            await asyncio.sleep(0.1)
        raise DriverError("the browser did not open its automation port in time")

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None:
            self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except TimeoutError:
                self.proc.kill()
                await self.proc.wait()
        for _ in range(10):  # Windows keeps files locked for a moment
            shutil.rmtree(self.profile, ignore_errors=True)
            if not self.profile.exists():
                return
            await asyncio.sleep(0.2)


def no_display() -> bool:
    return sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
