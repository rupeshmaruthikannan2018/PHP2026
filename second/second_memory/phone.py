"""The same memory inside the Android app. Python runs in the page's worker, so there is no server and no network.

The page sends the requests it would send to the web server, and ``App.call`` answers them. The small language
model is run by JavaScript; this module prepares its input, because the usual tokenizer has no build for the browser.
"""

from __future__ import annotations

import base64
import json
import unicodedata
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .ledger import load_key
from .meaning import CLEAR, NAME, PREFIX, ask, by_word, centres, settle, writing
from .memory import Memory
from .server import Access, Api
from .text import glossed

OWNER = Access("me", "owner")


class Pieces:
    """What the model's own tokenizer does, in plain Python: the likeliest way to put each word together from known pieces."""

    def __init__(self, vocab: list[tuple[str, float]], limit: int = 256) -> None:
        self.start, self.end, self.unknown = 0, 2, 3
        self.pieces = {piece: (n, score) for n, (piece, score) in enumerate(vocab) if n > 3}
        self.longest = max(map(len, self.pieces))
        self.missing = min(score for _, score in self.pieces.values()) - 10
        self.limit = limit
        self._word = lru_cache(maxsize=20_000)(self._split)

    def _split(self, word: str) -> tuple[int, ...]:
        """The best path through the word, from its first letter to its last."""
        best: list[tuple[float, int, int]] = [(0.0, 0, 0)]  # score, where the last piece starts, its number
        for end in range(1, len(word) + 1):
            found = (best[end - 1][0] + self.missing, end - 1, self.unknown)
            for start in range(max(0, end - self.longest), end):
                known = self.pieces.get(word[start:end])
                if known and best[start][0] + known[1] > found[0]:
                    found = (best[start][0] + known[1], start, known[0])
            best.append(found)
        out: list[int] = []
        at = len(word)
        while at:
            _, at, piece = best[at]
            if not (piece == self.unknown and out and out[-1] == self.unknown):
                out.append(piece)
        return tuple(reversed(out))

    def encode(self, text: str) -> list[int]:
        # The model learned the invisible joiners of Indian scripts as spaces.
        kept = "".join(" " if c.isspace() or c in "\u200b\u200c\u200d\u200e\u200f\ufeff\u2581" else c for c in text
                       if c.isspace() or unicodedata.category(c) != "Cc")
        ids: list[int] = []
        for word in unicodedata.normalize("NFKC", kept).split():
            ids += self._word("\u2581" + word)
        return [self.start, *ids[: self.limit - 2], self.end]


class PhoneModel:
    """Turns texts into vectors. ``run`` takes the ids and mask as bytes and gives the model's output as bytes."""

    name, clear, ask = NAME, CLEAR, staticmethod(ask)

    def __init__(self, vocab: list[tuple[str, float]], run: Callable[[bytes, bytes, int, int], bytes], batch: int = 16,
                 known: dict[str, bytes] | None = None) -> None:
        self.pieces = Pieces(vocab)
        self.known = known or {}  # the shipped examples, worked out when the app was built
        self.middles = centres()
        self.run = run
        self.batch = batch

    @classmethod
    def shipped(cls, words: str, known: str, run: Callable[[bytes, bytes, int, int], bytes]) -> PhoneModel:
        """From the two files that app/build.py makes."""
        return cls(json.loads(words), run, known={t: base64.b64decode(v) for t, v in json.loads(known).items()})

    def embed(self, texts: list[str]) -> list[bytes]:
        new = [t for t in dict.fromkeys(texts) if t not in self.known]
        made = dict(zip(new, self._work_out(new), strict=True))
        return [made.get(t) or self.known[t] for t in texts]

    def words(self, texts: list[str]) -> list[Any]:
        """For each text, one row of numbers for each word between spaces, as the word is meant in that sentence."""
        import numpy as np

        out = []
        for text in texts:
            words = [self.pieces.encode(w)[1:-1] for w in (PREFIX.strip(), *text.split())]
            belongs = [None, *(n for n, pieces in enumerate(words) for _ in pieces), None]
            ids = [self.pieces.start, *(p for pieces in words for p in pieces), self.pieces.end]
            given = np.array([ids], dtype=np.int64)
            made = np.frombuffer(self.run(given.tobytes(), np.ones_like(given).tobytes(), 1, len(ids)), dtype=np.float32)
            out.append(by_word(made.reshape(len(ids), -1), [None if w is None else w - 1 for w in belongs], len(text.split())))
        return out

    def _work_out(self, texts: list[str]) -> list[bytes]:
        import numpy as np

        ids = [self.pieces.encode(PREFIX + glossed(t)) for t in texts]
        out = [b""] * len(texts)
        order = sorted(range(len(texts)), key=lambda n: len(ids[n]))
        for start in range(0, len(order), self.batch):
            part = order[start : start + self.batch]
            wide = max(len(ids[n]) for n in part)
            given = np.zeros((len(part), wide), dtype=np.int64)
            mask = np.zeros_like(given)
            for row, n in enumerate(part):
                given[row, : len(ids[n])] = ids[n]
                mask[row, : len(ids[n])] = 1
            made = np.frombuffer(self.run(given.tobytes(), mask.tobytes(), len(part), wide), dtype=np.float32)
            middles = self.middles[[writing(texts[n]) for n in part]]
            for n, vector in zip(part, settle(made.reshape(len(part), wide, -1), mask, middles), strict=True):
                out[n] = vector
        return out


class App:
    def __init__(self, folder: str, model: PhoneModel | None = None) -> None:
        home = Path(folder)
        self.memory = Memory(home / "memory.db", key=load_key(home / "key"), embedder=model)
        # One file that is complete after every change, because the app saves the file and not single writes.
        self.memory.db.execute("PRAGMA journal_mode=DELETE")
        self.api = Api(self.memory, {})

    def warm_up(self) -> None:
        while self.memory.index_missing():
            pass
        if self.memory.mind:
            self.memory.mind.warm_up()

    def call(self, method: str, address: str, body: str) -> str:
        url = urlsplit(address)
        if (method, url.path) not in self.api.routes:
            return json.dumps([404, {"error": "there is nothing at this address"}])
        given = json.loads(body) if method == "POST" else {k: v[-1] for k, v in parse_qs(url.query).items()}
        status, reply = self.api.respond(method, url.path, OWNER, given)
        return json.dumps([int(status), reply], ensure_ascii=False)
