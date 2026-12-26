"""Text from files the portal links to. Parsed in a separate process, never raises."""

from __future__ import annotations

import html.parser
import io
import subprocess
import sys
from pathlib import Path

from .models import Attachment

MAX_BYTES = 2_000_000
MAX_PAGES = 20
MAX_CHARS = 20_000

_PDF = f"""
import io, sys
try:
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
except Exception:
    pass  # not available on Windows; the time limit still applies
from pypdf import PdfReader
reader = PdfReader(io.BytesIO(sys.stdin.buffer.read()))
text = "\\n".join((p.extract_text() or "") for p in reader.pages[:{MAX_PAGES}])
sys.stdout.buffer.write(text[:{MAX_CHARS}].encode("utf-8", "replace"))
"""


class _Text(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.out: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        self.skip += tag in ("script", "style")

    def handle_endtag(self, tag):
        self.skip -= tag in ("script", "style") and self.skip > 0

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.out.append(data.strip())


def _pdf_here(data: bytes) -> str:
    from pypdf import PdfReader

    return "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(data)).pages[:MAX_PAGES])


def parse(name: str, data: bytes, content_type: str = "") -> Attachment:
    name = Path(name).name[:120]
    if len(data) > MAX_BYTES:
        return Attachment(name=name, text="", error="file is too large to read")
    try:
        if data[:5] == b"%PDF-" and sys.platform == "emscripten":
            text = _pdf_here(data)  # the Android app cannot start a process; the page's sandbox holds it instead
        elif data[:5] == b"%PDF-":
            # Not -I: that would hide a pypdf that was installed for this user only.
            run = subprocess.run([sys.executable, "-E", "-P", "-c", _PDF], input=data, capture_output=True, timeout=15)
            if run.returncode:
                return Attachment(name=name, text="", error="PDF could not be read")
            text = run.stdout.decode("utf-8", "replace")
        elif "html" in content_type or name.lower().endswith((".html", ".htm")):
            parser = _Text()
            parser.feed(data.decode("utf-8", "replace"))
            text = "\n".join(parser.out)
        elif "text" in content_type or name.lower().endswith((".txt", ".csv")):
            text = data.decode("utf-8", "replace")
        else:
            return Attachment(name=name, text="", error="file type is not supported")
    except Exception as e:
        return Attachment(name=name, text="", error=f"could not be read ({type(e).__name__})")
    return Attachment(name=name, text=text[:MAX_CHARS])
