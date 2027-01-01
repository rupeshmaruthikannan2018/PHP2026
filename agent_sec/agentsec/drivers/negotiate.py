"""Capability negotiation: which browsers are here, and which protocol each speaks."""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from .base import Driver
from .bidi import BiDiDriver
from .cdp import CDPDriver
from .http_readonly import HTTPReadOnlyDriver
from .webkit import WebKitDriver


@dataclass(frozen=True)
class Choice:
    key: str
    label: str
    protocol: str
    path: str = ""


def _first(env: str, names: list[str], paths: list[str]) -> str:
    if os.environ.get(env):
        return os.environ[env]
    for name in names:
        if found := shutil.which(name):
            return found
    return next((p for p in map(os.path.expandvars, paths) if Path(p).is_file()), "")


def _windows(tail: str) -> list[str]:
    return [f"%{root}%\\{tail}" for root in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData")]


def available() -> list[Choice]:
    """Strongest protocol first."""
    mac = "/Applications/{0}.app/Contents/MacOS/{0}".format
    chrome = _first("AGENTSEC_CHROMIUM", ["google-chrome", "chromium", "chromium-browser"], [mac("Google Chrome"), mac("Chromium"), *_windows("Google\\Chrome\\Application\\chrome.exe"), "/opt/pw-browsers/chromium"])
    edge = _first("AGENTSEC_EDGE", ["microsoft-edge"], [mac("Microsoft Edge"), *_windows("Microsoft\\Edge\\Application\\msedge.exe")])
    firefox = _first("AGENTSEC_FIREFOX", ["firefox"], ["/Applications/Firefox.app/Contents/MacOS/firefox", *_windows("Mozilla Firefox\\firefox.exe")])
    webkit = _first("AGENTSEC_WEBKIT_DRIVER", ["safaridriver" if sys.platform == "darwin" else "WebKitWebDriver"], [])
    found = [
        Choice("chromium", "Chrome", "cdp", chrome),
        Choice("edge", "Edge", "cdp", edge),
        Choice("firefox", "Firefox", "bidi", firefox),
        Choice("webkit", "Safari" if sys.platform == "darwin" else "WebKit", "webkit", webkit),
    ]
    return [c for c in found if c.path] + [Choice("http", "No browser (read only)", "http-readonly")]


def create(choice: Choice, downloads: Path, headless: bool = False) -> Driver:
    if choice.protocol == "cdp":
        return CDPDriver(downloads, choice.path, headless)
    if choice.protocol == "bidi":
        return BiDiDriver(downloads, choice.path, headless)
    if choice.protocol == "webkit":
        browser = _first("AGENTSEC_WEBKIT_BROWSER", [], [f"/usr/lib/{arch}-linux-gnu/webkit2gtk-4.1/MiniBrowser" for arch in ("x86_64", "aarch64")])
        return WebKitDriver(downloads, choice.path, browser)
    return HTTPReadOnlyDriver(downloads)
