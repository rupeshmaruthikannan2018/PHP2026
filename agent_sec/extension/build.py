"""Packages the extension: python extension/build.py

dist/chromium  Chrome, Edge, Brave (this folder can also be loaded as it is)
dist/firefox   Firefox: a sidebar instead of a side panel, and an event page
dist/chrome-alone, dist/firefox-alone  The same without the agent program: Python and the agent run inside the panel
Safari: run `xcrun safari-web-extension-converter dist/chromium` on a Mac with Xcode.
"""

import json
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = ["background.js", "extractor.js", "hold.js", "panel.html", "panel.css", "panel.js", "icons/icon128.png"]


def for_firefox(base: dict) -> dict:
    firefox = {k: v for k, v in base.items() if k not in ("side_panel", "minimum_chrome_version", "key")}
    firefox["background"] = {"scripts": ["background.js"]}
    firefox["sidebar_action"] = {"default_title": base["name"], "default_panel": "panel.html", "default_icon": "icons/icon128.png"}
    firefox["permissions"] = [p for p in base["permissions"] if p != "sidePanel"]
    # Firefox's default policy turns ws:// into wss://, which would cut the panel off from the local agent.
    firefox["content_security_policy"] = {"extension_pages": "script-src 'self'; object-src 'none'"}
    firefox["browser_specific_settings"] = {"gecko": {"id": "safe-portal-agent@agentsec.local", "strict_min_version": "128.0"}}
    return firefox


def build(out: Path) -> None:
    base = json.loads((HERE / "manifest.json").read_text("utf-8"))
    firefox = for_firefox(base)
    for name, manifest in (("chromium", base), ("firefox", firefox)):
        folder = out / name
        shutil.rmtree(folder, ignore_errors=True)
        for f in FILES:
            (folder / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(HERE / f, folder / f)
        (folder / "manifest.json").write_text(json.dumps(manifest, indent=2), "utf-8")
        shutil.make_archive(str(out / f"safe-web-agent-{name}"), "zip", folder)
        print(folder)


def build_alone(out: Path) -> None:
    sys.path.insert(0, str(HERE.parent / "app"))
    from build import agent  # app/build.py, which packs the same Python for the phone

    folder = out / "chrome-alone"
    shutil.rmtree(folder, ignore_errors=True)
    agent(folder / "runtime")  # the Python side
    for f in FILES:
        (folder / f).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(HERE / f, folder / f)
    shutil.copy(HERE / "alone" / "local.js", folder / "local.js")
    shutil.copy(HERE.parent / "app" / "web" / "agent.mjs", folder / "agent.mjs")
    page = (HERE / "panel.html").read_text("utf-8")
    (folder / "panel.html").write_text(page.replace('<script src="panel.js">', '<script src="local.js"></script>\n    <script src="panel.js">'), "utf-8")
    manifest = json.loads((HERE / "manifest.json").read_text("utf-8"))
    del manifest["key"]  # the other build has it, so both can be installed
    manifest["permissions"] = [p for p in manifest["permissions"] if p != "nativeMessaging"]
    manifest["host_permissions"] = ["https://integrate.api.nvidia.com/*"]
    manifest["content_security_policy"] = {"extension_pages": "script-src 'self' 'wasm-unsafe-eval'; object-src 'none'; connect-src 'self' https://integrate.api.nvidia.com"}
    firefox = for_firefox(manifest) | {"content_security_policy": manifest["content_security_policy"]}
    firefox["browser_specific_settings"] = {"gecko": {"id": "safe-web-agent-alone@agentsec.local", "strict_min_version": "128.0"}}
    twin = out / "firefox-alone"
    shutil.rmtree(twin, ignore_errors=True)
    shutil.copytree(folder, twin)
    for place, what in ((folder, manifest), (twin, firefox)):
        (place / "manifest.json").write_text(json.dumps(what, indent=2), "utf-8")
        shutil.make_archive(str(out / f"safe-web-agent-{place.name}"), "zip", place)
        print(place)


if __name__ == "__main__":
    build(HERE.parent / "dist")
    build_alone(HERE.parent / "dist")
