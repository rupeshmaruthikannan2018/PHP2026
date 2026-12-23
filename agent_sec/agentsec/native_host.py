"""Native messaging host: lets the installed extension start the agent and pair by itself.

    python -m agentsec install-host            register it with the browsers on this computer
    python -m agentsec install-host --remove

The browser starts this program only for the extension named in the manifest. It hands over
the pairing code and starts the agent when it is not running. All other traffic uses the
paired local connection.
"""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path

NAME = "com.agentsec.host"
CHROMIUM_ID = "hbiofkjabcpfjfbfobolipoioiofbhgk"
FIREFOX_ID = "safe-portal-agent@agentsec.local"
PORT = 8765
ROOT = Path(__file__).resolve().parents[1]


def _listening() -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", PORT)) == 0


def _start_agent(folder: Path) -> bool:
    folder.mkdir(parents=True, exist_ok=True)
    # The agent must outlive this program. On Windows it also has to leave the browser's job; not every job allows that.
    quiet = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW, CREATE_NEW_PROCESS_GROUP
    tries: list[dict] = [{"creationflags": quiet | 0x01000000}, {"creationflags": quiet}] if sys.platform == "win32" else [{"start_new_session": True}]
    with (folder / "agent.log").open("ab") as log:
        for i, how in enumerate(tries):
            try:
                subprocess.Popen([sys.executable, "-m", "agentsec", "serve"], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=log, **how)
                break
            except OSError:
                if i == len(tries) - 1:
                    raise
    for _ in range(60):
        if _listening():
            return True
        time.sleep(0.25)
    return False


def answer(message: dict) -> dict:
    from .server import pairing_code

    if message.get("type") != "pair":
        return {"error": "unknown message"}
    folder = Path(os.environ.get("AGENTSEC_HOME", Path.home() / ".agentsec"))
    if not _listening() and not _start_agent(folder):
        return {"error": f"the agent did not start; see {folder / 'agent.log'}"}
    return {"code": pairing_code(folder)}


def main() -> None:
    size = sys.stdin.buffer.read(4)
    if len(size) < 4:
        return
    length = struct.unpack("=I", size)[0]
    try:
        out = answer(json.loads(sys.stdin.buffer.read(min(length, 65536))))
    except Exception as e:
        out = {"error": type(e).__name__}
    data = json.dumps(out).encode()
    sys.stdout.buffer.write(struct.pack("=I", len(data)) + data)
    sys.stdout.buffer.flush()


# ------------------------------------------------------------------ installing


def _places() -> list[tuple[str, Path | str, str]]:
    """(browser, manifest folder or Windows registry key, kind)"""
    home = Path.home()
    if sys.platform == "win32":
        return [
            ("Chrome", r"Software\Google\Chrome\NativeMessagingHosts", "chromium"),
            ("Edge", r"Software\Microsoft\Edge\NativeMessagingHosts", "chromium"),
            ("Firefox", r"Software\Mozilla\NativeMessagingHosts", "firefox"),
        ]
    if sys.platform == "darwin":
        base = home / "Library" / "Application Support"
        return [
            ("Chrome", base / "Google/Chrome/NativeMessagingHosts", "chromium"),
            ("Edge", base / "Microsoft Edge/NativeMessagingHosts", "chromium"),
            ("Firefox", base / "Mozilla/NativeMessagingHosts", "firefox"),
        ]
    return [
        ("Chrome", home / ".config/google-chrome/NativeMessagingHosts", "chromium"),
        ("Chromium", home / ".config/chromium/NativeMessagingHosts", "chromium"),
        ("Edge", home / ".config/microsoft-edge/NativeMessagingHosts", "chromium"),
        ("Firefox", home / ".mozilla/native-messaging-hosts", "firefox"),
    ]


def _launcher(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        path = folder / "native_host.bat"
        path.write_text(f'@echo off\r\ncd /d "{ROOT}"\r\n"{sys.executable}" -m agentsec.native_host\r\n', "utf-8")
    else:
        path = folder / "native_host.sh"
        path.write_text(f'#!/bin/sh\ncd "{ROOT}" && exec "{sys.executable}" -m agentsec.native_host\n', "utf-8")
        path.chmod(0o700)
    return path


def manifest(kind: str, launcher: Path) -> dict:
    allowed = {"allowed_origins": [f"chrome-extension://{CHROMIUM_ID}/"]} if kind == "chromium" else {"allowed_extensions": [FIREFOX_ID]}
    return {"name": NAME, "description": "Starts and pairs Safe Portal Agent", "path": str(launcher), "type": "stdio", **allowed}


def install(folder: Path, remove: bool = False) -> list[str]:
    """Current user only. Returns the browsers that were changed."""
    done = []
    launcher = _launcher(folder)
    for browser, place, kind in _places():
        if isinstance(place, str):
            import winreg

            key = f"{place}\\{NAME}"
            if remove:
                try:
                    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
                except FileNotFoundError:
                    continue
            else:
                file = folder / f"native_host_{kind}.json"
                file.write_text(json.dumps(manifest(kind, launcher), indent=2), "utf-8")
                with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
                    winreg.SetValueEx(k, "", 0, winreg.REG_SZ, str(file))
        else:
            file = place / f"{NAME}.json"
            if remove:
                if not file.exists():
                    continue
                file.unlink()
            else:
                place.mkdir(parents=True, exist_ok=True)
                file.write_text(json.dumps(manifest(kind, launcher), indent=2), "utf-8")
        done.append(browser)
    return done


if __name__ == "__main__":
    main()
