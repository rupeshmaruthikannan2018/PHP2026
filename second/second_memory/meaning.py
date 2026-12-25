"""What the computer and the phone share about the small language model: how its output becomes one vector for a text."""

from __future__ import annotations

import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path
from typing import Any

NAME = "multilingual-e5-small-2"  # stored with the vectors; those of another model cannot be compared with these
PREFIX = "query: "  # the model was trained to expect it
# How clear a sign must be with this model: "steers" was chosen on the first set in bench/unseen.json,
# "answers" and "forget" on the rounds in bench/tester.json that were already used for fixing.
CLEAR = {"steers": 0.6, "answers": 0.4, "forget": 0.06}
WRITINGS = ("LATIN", "TAMIL", "DEVANAGARI", "TELUGU", "MALAYALAM", "KANNADA", "BENGALI")


def writing(text: str) -> int:
    """The writing system most of the text is in, as a row of ``centres``. One that has no row counts as Latin."""
    seen = Counter(unicodedata.name(c, "?").split()[0] for c in text if c.isalpha())
    most = max(seen, key=lambda k: seen[k], default="LATIN")
    return WRITINGS.index(most) if most in WRITINGS else 0


def centres() -> Any:
    """The average vector of ordinary sentences, for each writing system.

    Without taking it away, this model finds everything alike, and two Tamil sentences more alike than a Tamil and an
    English one that say the same. ``bench/centres.py`` made the file.
    """
    import numpy

    return numpy.frombuffer((Path(__file__).parent / "centres.f32").read_bytes(), dtype=numpy.float32).reshape(len(WRITINGS), -1)


@lru_cache(maxsize=1)
def _asking() -> Any:
    import numpy

    raw = (Path(__file__).parent / "asking.f16").read_bytes()
    return numpy.frombuffer(raw, dtype=numpy.float16).reshape(384, 384).astype(numpy.float32)


def ask(vector: bytes) -> bytes:
    """The vector of a question, turned towards the notes that answer it. ``bench/asking.py`` learned how."""
    import numpy as np

    q = np.frombuffer(vector, dtype=np.float32)
    turned = q + q @ _asking()
    return bytes((turned / max(float(np.linalg.norm(turned)), 1e-9)).astype(np.float32).tobytes())


def settle(hidden: Any, mask: Any, middles: Any) -> list[bytes]:
    """One vector of length 1 for each text, from the model's output for each of its pieces and the text's own centre."""
    import numpy as np

    m = mask[..., None].astype(np.float32)
    v = (hidden * m).sum(1) / np.maximum(m.sum(1), 1e-9)
    v = v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9) - middles
    v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
    return [row.astype(np.float32).tobytes() for row in v]


def by_word(hidden: Any, belongs: list[int | None], count: int) -> Any:
    """The average over the pieces of each word. ``belongs`` tells the word of each piece; -1 is the prefix."""
    import numpy as np

    out = np.zeros((count, hidden.shape[1]), np.float32)
    seen = np.zeros(count, np.float32)
    for piece, word in enumerate(belongs):
        if word is not None and 0 <= word < count:
            out[word] += hidden[piece]
            seen[word] += 1
    return out / np.maximum(seen, 1)[:, None]
