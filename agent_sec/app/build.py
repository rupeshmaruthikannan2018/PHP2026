"""Builds the Android app: python app/build.py [--web] [--debug]

--web    only the web files, in dist/app-web (what the tests use)
--debug  an APK that a computer can inspect

Needs Ubuntu or Debian with: apt install apksigner zipalign dalvik-exchange default-jdk
Android's own class library and aapt2 are downloaded from dl.google.com, each pinned to one exact file.
The signing key is dist/signing.keystore, or the file named by AGENTSEC_KEYSTORE. Keep it:
Android installs an update over the old app only when both are signed with the same key.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
DIST = ROOT / "dist"
ANDROID = ("https://dl.google.com/android/repository/platform-35_r02.zip", "0988cacad01b38a18a47bac14a0695f246bc76c1b06c0eeb8eb0dc825ab0c8e0")
AAPT2 = ("https://dl.google.com/android/maven2/com/android/tools/build/aapt2/8.13.2-14304508/aapt2-8.13.2-14304508-linux.jar", "839609d6d776d6dd60a02aa577d97193ce3e650cf1deaabf062321e23bbd6bf6")

# Python for the browser and the libraries that the agent uses, each pinned to one exact file.
PYODIDE = ("https://registry.npmjs.org/pyodide/-/pyodide-314.0.8.tgz", "9a52704e0ae5b07aaacb8e4fed9f1658e8024694a078695ea45ac79dee4cefcb")
PYODIDE_FILES = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json")
WHEELS = {
    "https://files.pythonhosted.org/packages/99/91/8acff4f5e50511b911bbccb72b8628a49c68ce14148cd9f6431094859a90/annotated_types-0.8.0-py3-none-any.whl":
        "f072f4d804ea359e4eaf198b1af7a8b0943881a87f31bb764f8bf219bb9419e0",
    "https://files.pythonhosted.org/packages/8a/8c/824a686c4ba815ddb0722f9e66272088bccd4e1ae1d2f7015375e4a4fc7f/pydantic-2.14.4-py3-none-any.whl":
        "653a2ad9f6d8858529c77c72717d0ea991d6c6837fe683246b2f4b2bbfc3fadc",
    "https://files.pythonhosted.org/packages/83/47/375ab34f3907a0f40cebe2c3cea3e2c25dcf58e0f591991b85604b7258fc/pydantic_core-2.50.5-cp314-cp314-pyemscripten_2026_0_wasm32.whl":
        "b2910ec0fa5aeb9bef70156f2b79f4783978fdcfaa7b2f1b5d1814458d2e79a1",
    "https://files.pythonhosted.org/packages/22/9e/d1dfa9f3fe72390050fff365c34137aab93f9d46771046fdd33ba0281ada/pypdf-7.4.2-py3-none-any.whl":
        "50c057d2928b337757944aff50d9da4f72666381f9f94f3684f490f1380bd3f7",
    "https://files.pythonhosted.org/packages/49/d3/b8441a820a491ddfc024b0b0cf0393375b75ea13866d9c66727e54c2fc80/typing_extensions-4.16.0-py3-none-any.whl":
        "481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8",
    "https://files.pythonhosted.org/packages/de/0c/ea2544850a7c135e15033a5c7a8e7211136184b7ae63e2239d557c2b3019/typing_inspection-0.4.5-py3-none-any.whl":
        "bc210535442b39e1bf2805e0c7a17dfd6a4ace760c84c7f7d16245d23a6b1c39",
}
PANEL = ("panel.css", "panel.js", "extractor.js", "hold.js", "icons/icon128.png")
# What the app never runs: the computer's server, its drivers and its helper processes.
COMPUTER_ONLY = {"__main__.py", "server.py", "native_host.py", "promptshield_worker.py", "attach.py", "negotiate.py", "cdp.py", "bidi.py", "webkit.py", "rpc.py", "process.py", "http_readonly.py"}
CSP = "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; connect-src 'self'; style-src 'self'; img-src 'self'"


def fetch(url: str, sha256: str) -> bytes:
    cached = DIST / "downloads" / url.rsplit("/", 1)[-1]
    data = cached.read_bytes() if cached.exists() else urllib.request.urlopen(url, timeout=120).read()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise SystemExit(f"{url} is not the file this app was built with")
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(data)
    return data


def agent(runtime: Path) -> None:
    """Python for the browser, with the agent in it."""
    runtime.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(fetch(*PYODIDE))) as tar:
        for name in PYODIDE_FILES:
            (runtime / name).write_bytes(tar.extractfile(f"package/{name}").read())
    for url, digest in WHEELS.items():
        (runtime / url.rsplit("/", 1)[-1]).write_bytes(fetch(url, digest))
    with zipfile.ZipFile(runtime / "agentsec.whl", "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted((ROOT / "agentsec").rglob("*.py")):
            if f.name not in COMPUTER_ONLY:
                z.write(f, f.relative_to(ROOT))
    (runtime / "files.json").write_text(json.dumps({"wheels": sorted(p.name for p in runtime.glob("*.whl"))}))


def web(out: Path) -> None:
    shutil.rmtree(out, ignore_errors=True)
    agent(out / "runtime")
    for name in PANEL:
        (out / name).parent.mkdir(exist_ok=True)
        shutil.copy(ROOT / "extension" / name, out / name)
    for f in (HERE / "web").iterdir():
        shutil.copy(f, out / f.name)
    page = (ROOT / "extension" / "panel.html").read_text("utf-8")
    page = page.replace("<title>", f'<meta http-equiv="Content-Security-Policy" content="{CSP}" />\n    <title>')
    (out / "panel.html").write_text(page.replace('<script src="panel.js">', '<script src="app.js"></script>\n    <script src="panel.js">'), "utf-8")


def run(*command: object) -> None:
    done = subprocess.run([str(c) for c in command], capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"{command[0]} failed:\n{done.stdout[-3000:]}{done.stderr[-3000:]}")


def apk(debug: bool) -> Path:
    work = DIST / "app"
    shutil.rmtree(work, ignore_errors=True)
    for d in ("classes", "assets", "res/drawable-xxhdpi"):
        (work / d).mkdir(parents=True)
    web(work / "assets" / "web")
    shutil.copy(ROOT / "extension/icons/icon128.png", work / "res/drawable-xxhdpi/icon.png")
    with zipfile.ZipFile(io.BytesIO(fetch(*ANDROID))) as z:
        (work / "android.jar").write_bytes(z.read("android-35/android.jar"))
    with zipfile.ZipFile(io.BytesIO(fetch(*AAPT2))) as z:
        (work / "aapt2").write_bytes(z.read("aapt2"))
    (work / "aapt2").chmod(0o755)
    run("javac", "-nowarn", "--release", "8", "-cp", work / "android.jar", "-d", work / "classes", *(HERE / "java").rglob("*.java"))
    run("dalvik-exchange", "--dex", "--min-sdk-version=26", f"--output={work / 'classes.dex'}", work / "classes")
    raw, aligned = work / "raw.apk", work / "aligned.apk"
    run(work / "aapt2", "compile", "--dir", work / "res", "-o", work / "res.zip")
    run(work / "aapt2", "link", "--manifest", HERE / "AndroidManifest.xml", "-A", work / "assets", "-I", work / "android.jar", "-0", "arsc", "-o", raw, *(["--debug-mode"] if debug else []), work / "res.zip")
    with zipfile.ZipFile(raw, "a", zipfile.ZIP_DEFLATED) as z:
        z.write(work / "classes.dex", "classes.dex")
    run("zipalign", "-f", "4", raw, aligned)
    key = Path(os.environ.get("AGENTSEC_KEYSTORE", DIST / "signing.keystore"))
    if not key.exists():
        run("keytool", "-genkeypair", "-keystore", key, "-storepass", "agentsec", "-alias", "app", "-keyalg", "RSA", "-keysize", "3072", "-validity", "10000", "-dname", "CN=Safe Web Agent")
    out = DIST / ("safe-web-agent-debug.apk" if debug else "safe-web-agent.apk")
    run("apksigner", "sign", "--ks", key, "--ks-pass", "pass:agentsec", "--out", out, aligned)
    run("apksigner", "verify", "--min-sdk-version", "26", out)
    return out


if __name__ == "__main__":
    if "--web" in sys.argv:
        web(DIST / "app-web")
        print(DIST / "app-web")
    else:
        print(apk("--debug" in sys.argv))
