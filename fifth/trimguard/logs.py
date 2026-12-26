"""Open log files of any cloud, and tell whose they are from what is in them."""
from __future__ import annotations

import gzip
import json
from pathlib import Path

from .textfile import encoding

NAMES = (".json", ".json.gz", ".jsonl", ".jsonl.gz", ".ndjson", ".ndjson.gz", ".log", ".log.gz")
# Words that only one kind of log has, in the order they are looked for.
MARKS = [("kubernetes", ('"audit.k8s.io/',)), ("gcp", ('"protoPayload"', "cloudaudit.googleapis.com")),
         ("aws", ('"eventSource"', '"userIdentity"', '"CloudTrailEvent"')),
         ("azure", ('"operationName"', '"resourceProviderName"', '"eventDataId"'))]


def open_text(path: Path):
    how = gzip.open if path.suffix == ".gz" else open
    with how(path, "rb") as fh:
        code = encoding(fh.read(2))
    return how(path, "rt", encoding=code)


def files(source) -> list[Path]:
    """Every log file in a file, a folder tree, or a list of them, in a fixed order."""
    out = []
    for s in source if isinstance(source, (list, tuple)) else [source]:
        s = Path(s)
        out += [s] if s.is_file() else sorted(p for p in s.rglob("*") if p.is_file() and p.name.endswith(NAMES))
    return list(dict.fromkeys(out))


def records(path: Path):
    """Entries of a JSON list, of {"Records": [...]} and the like, or one per line. None stands for one that cannot be read.

    Exports to a storage bucket often hold one entry per line in a file named .json, so the content
    decides and not the name.
    """
    with open_text(path) as fh:
        first = fh.readline()
        while first and not first.strip():
            first = fh.readline()
        if not first:
            return
        try:
            entry = json.loads(first)
        except ValueError:
            entry = None
        if entry is None and not path.name.removesuffix(".gz").endswith((".jsonl", ".ndjson")):
            try:
                entry = json.loads(first + fh.read())
            except ValueError:
                if not first.lstrip().startswith("{") or len(first.strip()) < 3:
                    raise
                fh.seek(0)  # one entry per line after all, and the first one is damaged
                fh.readline()
                entry = None
        if isinstance(entry, list):
            yield from entry
            return
        yield from _unwrap(entry)
        for line in fh:
            if line.strip():
                try:
                    yield from _unwrap(json.loads(line))
                except ValueError:
                    yield None


def _unwrap(entry):
    if isinstance(entry, dict):
        if isinstance(entry.get("Events"), list):  # `aws cloudtrail lookup-events`
            yield from map(_looked_up, entry["Events"])
            return
        for key in ("Records", "records", "value"):
            if isinstance(entry.get(key), list):
                yield from entry[key]
                return
    yield entry


def _looked_up(entry):
    """The event history wraps each event as text. `lookedUp` tells the reader where it came from."""
    try:
        return {**json.loads(entry["CloudTrailEvent"]), "lookedUp": True}
    except (ValueError, KeyError, TypeError):
        return None


def cloud_of(path: Path) -> str | None:
    """aws, gcp, azure or kubernetes. None when the file holds none of their entries."""
    try:
        with open_text(path) as fh:
            seen = ""
            while len(seen) < 4_000_000:
                piece = fh.read(65536)
                if not piece:
                    break
                seen = seen[-64:] + piece if len(seen) > 65536 else seen + piece
                for cloud, marks in MARKS:
                    if any(m in seen for m in marks):
                        return cloud
    except (OSError, EOFError, UnicodeDecodeError):
        pass
    return None


def sort(source) -> tuple[dict[str, list[Path]], list[Path]]:
    """({cloud: its files}, files that hold no log this tool knows)."""
    out, unknown = {}, []
    for f in files(source):
        cloud = cloud_of(f)
        if cloud:
            out.setdefault(cloud, []).append(f)
        else:
            unknown.append(f)
    return out, unknown
