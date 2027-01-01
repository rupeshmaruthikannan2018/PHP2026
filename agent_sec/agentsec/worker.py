"""A helper process that answers one JSON line with one JSON line.

The model client and PromptShield run this way. Neither shares memory with the
vault, the gate or the browser, and a crash or hang in one cannot take them down.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import threading

_BASIC = ("PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "TMPDIR", "LANG", "APPDATA", "LOCALAPPDATA")
_NETWORK = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR")


class WorkerError(Exception):
    pass


class Worker:
    def __init__(self, command: list[str], env: tuple[str, ...] = (), extra: dict[str, str] | None = None, cwd: str | None = None):
        self.command, self.cwd = command, cwd
        self.env = {k: os.environ[k] for k in (*_BASIC, *_NETWORK, *env) if k in os.environ}
        self.env |= {"PYTHONIOENCODING": "utf-8", **(extra or {})}
        self._lock = threading.Lock()
        self._closed = False
        self._proc: subprocess.Popen | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()

    def _start(self) -> None:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(
                self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=self.env, cwd=self.cwd, text=True, encoding="utf-8", creationflags=flags,
            )
        except OSError as e:
            raise WorkerError(f"could not be started ({e.strerror})") from None
        self._lines = queue.Queue()
        threading.Thread(target=self._read, args=(self._proc, self._lines), daemon=True).start()

    @staticmethod
    def _read(proc: subprocess.Popen, lines: queue.Queue) -> None:
        for line in proc.stdout:  # type: ignore[union-attr]
            lines.put(line)
        lines.put(None)

    def request(self, message: dict, timeout: float) -> dict:
        """Blocking. Call it from a thread."""
        with self._lock:
            if self._closed:
                raise WorkerError("was closed")
            if self._proc is None or self._proc.poll() is not None:
                self._start()
            assert self._proc is not None and self._proc.stdin is not None
            try:
                self._proc.stdin.write(json.dumps(message) + "\n")
                self._proc.stdin.flush()
                line = self._lines.get(timeout=timeout)
            except queue.Empty:
                self._kill()  # a late answer must not be taken for the next one
                raise WorkerError("did not answer in time") from None
            except OSError:
                line = None
            if line is None:
                self._kill()
                raise WorkerError("stopped unexpectedly")
        answer = json.loads(line)
        if "error" in answer:
            raise WorkerError(str(answer["error"]))
        return answer

    def _kill(self) -> None:
        if self._proc is not None:
            self._proc.kill()
            self._proc.wait()
            self._proc = None

    def close(self) -> None:
        """Returns at once, also while a request is waiting: that request then fails."""
        self._closed = True
        proc = self._proc
        if proc is not None:
            proc.kill()
