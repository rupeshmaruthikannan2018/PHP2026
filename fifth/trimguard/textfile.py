"""Read and write text files as people really have them: Windows line endings, byte order marks, UTF-16."""
from __future__ import annotations

import codecs
import difflib
import json
from pathlib import Path


def encoding(start: bytes) -> str:
    """Windows PowerShell saves what a program prints as UTF-16, so logs can arrive like that."""
    return "utf-16" if start.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"


def _raw(path) -> str:
    data = Path(path).read_bytes()
    return data.decode(encoding(data))


def read(path) -> str:
    """The text with plain line endings, whatever the file uses."""
    return _raw(path).replace("\r\n", "\n")


def load(path):
    return json.loads(read(path))


def _lines(text: str) -> list[str]:
    """Split at line feeds only, as git does. str.splitlines also splits at a form feed and others."""
    return [x + "\n" for x in text.split("\n")[:-1]] + ([text.rsplit("\n", 1)[-1]] if not text.endswith("\n") and text else [])


def _dress(raw: str, new: str) -> list[str]:
    """The lines of `new`, each with the ending its file uses. Lines that did not change keep their own."""
    if "\r\n" not in raw:
        return _lines(new)
    old, fresh, out = _lines(raw), _lines(new), []
    usual = "\r\n" if raw.count("\r\n") * 2 >= raw.count("\n") else "\n"
    same = difflib.SequenceMatcher(None, [x.replace("\r\n", "\n") for x in old], fresh, autojunk=False)
    for tag, a, b, c, d in same.get_opcodes():
        out += old[a:b] if tag == "equal" else [x.replace("\n", usual) for x in fresh[c:d]]
    return out


def write(path, text: str):
    """Replace what a file says and keep its line endings and byte order mark."""
    Path(path).write_bytes(dressed(path, text))


def dressed(path, text: str) -> bytes:
    """What `write` puts into the file."""
    path = Path(path)
    before = path.read_bytes() if path.exists() else b""
    raw = before.decode(encoding(before))
    mark = codecs.BOM_UTF8 if before.startswith(codecs.BOM_UTF8) else b""
    return mark + "".join(_dress(raw, text)).encode("utf-8")


def diff(path, new: str, name: str) -> list[str]:
    """A unified diff that `git apply` takes, also for a file with Windows line endings."""
    raw = _raw(path)
    out = []
    for line in difflib.unified_diff(_lines(raw), _dress(raw, new), f"a/{name}", f"b/{name}"):
        out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return out
