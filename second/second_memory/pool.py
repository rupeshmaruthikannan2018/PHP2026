"""One database file per user, with a bounded number open at a time.

Writers in one SQLite file wait for each other. With a file each, users do not slow each other down,
a damaged file concerns one person, and deleting a user is deleting a file.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .memory import Memory


class MemoryPool:
    def __init__(self, folder: str | Path, *, key: bytes, max_open: int = 64, **options: Any) -> None:
        if max_open < 1:
            raise ValueError("max_open must be at least 1")
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.max_open = max_open
        self.options = options
        self._key = key
        self._lock = threading.Lock()
        self._open: OrderedDict[str, Memory] = OrderedDict()
        self._users: dict[str, int] = {}

    def _derive(self, use: str, space: str) -> bytes:
        return hmac.new(self._key, f"{use}\0{space}".encode(), hashlib.sha256).digest()

    def path(self, space: str) -> Path:
        """The file name says nothing about whose it is."""
        return self.folder / f"{self._derive('file', space).hex()[:40]}.db"

    @contextmanager
    def use(self, space: str) -> Iterator[Memory]:
        with self._lock:
            memory = self._open.pop(space, None)
            if memory is None:
                # Each file has its own key, so one user's file cannot be passed off as another's.
                memory = Memory(self.path(space), key=self._derive("key", space), **self.options)
            self._open[space] = memory
            self._users[space] = self._users.get(space, 0) + 1
        try:
            yield memory
        finally:
            with self._lock:
                self._users[space] -= 1
                if not self._users[space]:
                    del self._users[space]
                self._trim()

    def _trim(self) -> None:
        for space in list(self._open):
            if len(self._open) <= self.max_open:
                break
            if space not in self._users:  # never close a file someone is using
                self._open.pop(space).close()

    def close(self) -> None:
        with self._lock:
            while self._open:
                self._open.popitem()[1].close()

    def __enter__(self) -> MemoryPool:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
