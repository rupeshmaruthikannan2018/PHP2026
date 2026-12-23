"""Packages the extension: python extension/build.py

dist/chromium  Chrome, Edge, Brave (this folder can also be loaded as it is)
dist/firefox   Firefox: a sidebar instead of a side panel, and an event page
Safari: run `xcrun safari-web-extension-converter dist/chromium` on a Mac with Xcode.
"""

import json
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = ["background.js", "extractor.js", "panel.html", "panel.css", "panel.js", "icons/icon128.png"]


def build(out: Path) -> None:
    base = json.loads((HERE / "manifest.json").read_text("utf-8"))
    firefox = {k: v for k, v in base.items() if k not in ("side_panel", "minimum_chrome_version", "key")}
    firefox["background"] = {"scripts": ["background.js"]}
    firefox["sidebar_action"] = {"default_title": base["name"], "default_panel": "panel.html", "default_icon": "icons/icon128.png"}
    firefox["permissions"] = [p for p in base["permissions"] if p != "sidePanel"]
    # Firefox's default policy turns ws:// into wss://, which would cut the panel off from the local agent.
    firefox["content_security_policy"] = {"extension_pages": "script-src 'self'; object-src 'none'"}
    firefox["browser_specific_settings"] = {"gecko": {"id": "safe-portal-agent@agentsec.local", "strict_min_version": "128.0"}}
    for name, manifest in (("chromium", base), ("firefox", firefox)):
        folder = out / name
        shutil.rmtree(folder, ignore_errors=True)
        for f in FILES:
            (folder / f).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(HERE / f, folder / f)
        (folder / "manifest.json").write_text(json.dumps(manifest, indent=2), "utf-8")
        shutil.make_archive(str(out / f"safe-portal-agent-{name}"), "zip", folder)
        print(folder)


if __name__ == "__main__":
    build(HERE.parent / "dist")
