"""Builds the Android app: python app/build.py [--web] [--debug]

--web    only the web files, in app/dist/web (what the tests use)
--debug  an APK that a computer can inspect

Needs Ubuntu or Debian with: apt install aapt apksigner zipalign dalvik-exchange libandroid-23-java default-jdk
and, for the smaller language model: pip install onnx onnxruntime
The signing key is app/dist/signing.keystore, or the file named by SECOND_KEYSTORE. Keep it: Android installs an
update over the old app only when both are signed with the same key.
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
DIST = HERE / "dist"
SDK = Path(os.environ.get("SECOND_ANDROID_JAR", "/usr/lib/android-sdk/platforms/android-23/android.jar"))

# Each download is pinned to one exact file.
PYODIDE = ("https://registry.npmjs.org/pyodide/-/pyodide-314.0.8.tgz",
           "9a52704e0ae5b07aaacb8e4fed9f1658e8024694a078695ea45ac79dee4cefcb")
PYODIDE_FILES = ("pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "pyodide-lock.json")
ORT = ("https://registry.npmjs.org/onnxruntime-web/-/onnxruntime-web-1.31.1.tgz",
       "bdccdb9fbb9ab537247c0c734e9b1d2b1b338b4f2a09faa58f0dc1cfa27c312c")
ORT_FILES = ("ort.wasm.min.mjs", "ort-wasm-simd-threaded.mjs", "ort-wasm-simd-threaded.wasm")
NUMPY = ("https://files.pythonhosted.org/packages/17/b2/61f2d05541958d904dd53fc991ad5f40211958b96a78fd79ecc5f3b18d3f/numpy-2.6.0rc1-cp314-cp314-pyemscripten_2026_0_wasm32.whl",
         "e716de8a724cf127b8a0accf200d13cc1f985021dfa99894085ea60c16755da8")
# What the app never runs.
COMPUTER_ONLY = {"__main__.py", "cli.py", "mcp_server.py", "dense.py"}
CSP = ("default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; connect-src 'self'; style-src 'self'; "
       "img-src data:; base-uri 'none'; form-action 'none'")


def fetch(url: str, sha256: str) -> bytes:
    cached = DIST / "downloads" / url.rsplit("/", 1)[-1]
    data = cached.read_bytes() if cached.exists() else urllib.request.urlopen(url, timeout=300).read()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise SystemExit(f"{url} is not the file this app was built with")
    cached.parent.mkdir(parents=True, exist_ok=True)
    cached.write_bytes(data)
    return data


def unpack(source: tuple[str, str], folder: str, names: tuple[str, ...], out: Path) -> None:
    with tarfile.open(fileobj=io.BytesIO(fetch(*source))) as tar:
        for name in names:
            member = tar.extractfile(folder + name)
            assert member is not None
            (out / name).write_bytes(member.read())


def model(out: Path) -> None:
    """The same model as on a computer, with its numbers rounded to 8 bits: 23 MB instead of 90."""
    small = DIST / "model"
    if not (small / "model.onnx").exists():
        from onnxruntime.quantization import QuantType, quantize_dynamic

        sys.path.insert(0, str(ROOT))
        from second_memory.dense import download

        full = download(Path(os.environ.get("SECOND_MODEL") or DIST / "full-model"))
        small.mkdir(parents=True, exist_ok=True)
        quantize_dynamic(full / "model.onnx", small / "half.onnx", weight_type=QuantType.QInt8)
        shutil.copy(full / "tokenizer.json", small)
        (small / "half.onnx").rename(small / "model.onnx")
    for name in ("model.onnx", "tokenizer.json"):
        shutil.copy(small / name, out / name)


def web(out: Path) -> None:
    shutil.rmtree(out, ignore_errors=True)
    runtime = out / "runtime"
    runtime.mkdir(parents=True)
    unpack(PYODIDE, "package/", PYODIDE_FILES, runtime)
    unpack(ORT, "package/dist/", ORT_FILES, runtime)
    model(runtime)
    (runtime / "numpy.zip").write_bytes(fetch(*NUMPY))
    with zipfile.ZipFile(runtime / "second_memory.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted((ROOT / "second_memory").glob("*.*")):
            if f.name not in COMPUTER_ONLY:
                z.write(f, f.relative_to(ROOT))
    (runtime / "files.json").write_text(json.dumps(["numpy.zip", "second_memory.zip"]))
    for name in ("app.js", "style.css"):
        shutil.copy(ROOT / "second_memory/web" / name, out / name)
    for f in (HERE / "web").iterdir():
        shutil.copy(f, out / f.name)
    page = (ROOT / "second_memory/web/index.html").read_text("utf-8")
    for old, new in (("<title>", f'<meta http-equiv="Content-Security-Policy" content="{CSP}">\n<title>'),
                     ("<body>\n", '<body>\n<p id="opening" role="status">Opening your memory…</p>\n'),
                     ('<script src="/app.js">', '<script src="/phone.js"></script>\n<script src="/app.js">')):
        assert page.count(old) == 1, old
        page = page.replace(old, new)
    (out / "index.html").write_text(page, "utf-8")


def run(*command: object) -> None:
    done = subprocess.run([str(c) for c in command], capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"{command[0]} failed:\n{done.stdout[-3000:]}{done.stderr[-3000:]}")


def apk(debug: bool) -> Path:
    work = DIST / "apk"
    shutil.rmtree(work, ignore_errors=True)
    for d in ("classes", "assets"):
        (work / d).mkdir(parents=True)
    web(work / "assets" / "web")
    run("javac", "-nowarn", "--release", "8", "-cp", SDK, "-d", work / "classes", *(HERE / "java").rglob("*.java"))
    run("dalvik-exchange", "--dex", "--min-sdk-version=26", f"--output={work / 'classes.dex'}", work / "classes")
    raw, aligned = work / "raw.apk", work / "aligned.apk"
    run("aapt", "package", "-f", "-M", HERE / "AndroidManifest.xml", "-S", HERE / "res", "-A", work / "assets", "-I", SDK,
        "-0", "arsc", "-F", raw, *(["--debug-mode"] if debug else []))
    with zipfile.ZipFile(raw, "a", zipfile.ZIP_DEFLATED) as z:
        z.write(work / "classes.dex", "classes.dex")
    run("zipalign", "-f", "4", raw, aligned)
    key = Path(os.environ.get("SECOND_KEYSTORE", DIST / "signing.keystore"))
    if not key.exists():
        run("keytool", "-genkeypair", "-keystore", key, "-storepass", "second", "-alias", "app", "-keyalg", "RSA",
            "-keysize", "3072", "-validity", "10000", "-dname", "CN=Second Memory")
    out = DIST / ("second-memory-debug.apk" if debug else "second-memory.apk")
    run("apksigner", "sign", "--ks", key, "--ks-pass", "pass:second", "--out", out, aligned)
    run("apksigner", "verify", "--min-sdk-version", "26", out)
    return out


if __name__ == "__main__":
    if "--web" in sys.argv:
        web(DIST / "web")
        print(DIST / "web")
    else:
        print(apk("--debug" in sys.argv))
