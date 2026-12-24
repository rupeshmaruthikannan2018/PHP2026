"""The same memory inside the Android app. Python runs in the page's worker, so there is no server and no network.

The page sends the requests it would send to the web server, and ``App.call`` answers them. The small language
model is run by JavaScript; this module prepares its input, because the usual tokenizer has no build for the browser.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .ledger import load_key
from .memory import Memory
from .server import Access, Api

OWNER = Access("me", "owner")
_CJK = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f"


class WordPiece:
    """What the model's own tokenizer does, in plain Python: lower case, no accents, longest known piece first."""

    def __init__(self, tokenizer: dict[str, Any], limit: int = 256) -> None:
        self.vocab: dict[str, int] = tokenizer["model"]["vocab"]
        self.limit = limit
        self.unknown, self.start, self.end = (self.vocab[x] for x in ("[UNK]", "[CLS]", "[SEP]"))

    def _pieces(self, word: str) -> list[int]:
        if len(word) > 100:
            return [self.unknown]
        out, at = [], 0
        while at < len(word):
            for end in range(len(word), at, -1):
                found = self.vocab.get(("##" if at else "") + word[at:end])
                if found is not None:
                    break
            else:
                return [self.unknown]
            out.append(found)
            at = end
        return out

    def encode(self, text: str) -> list[int]:
        kept = "".join(" " if c in "\t\n\r" or unicodedata.category(c) == "Zs" else c for c in text
                       if c in "\t\n\r" or c not in "\0\ufffd" and not unicodedata.category(c).startswith("C"))
        kept = re.sub(rf"([{_CJK}])", r" \1 ", kept)
        kept = "".join(c for c in unicodedata.normalize("NFD", kept) if unicodedata.category(c) != "Mn").lower()
        split = "".join(f" {c} " if unicodedata.category(c).startswith("P") or c in "$+<=>^`|~" else c for c in kept)
        ids = [i for word in split.split() for i in self._pieces(word)]
        return [self.start, *ids[: self.limit - 2], self.end]


class PhoneModel:
    """Turns texts into vectors. ``run`` takes the ids and mask as bytes and gives the model's output as bytes."""

    def __init__(self, tokenizer: dict[str, Any], run: Callable[[bytes, bytes, int, int], bytes], batch: int = 16) -> None:
        self.words = WordPiece(tokenizer)
        self.run = run
        self.batch = batch

    def embed(self, texts: list[str]) -> list[bytes]:
        import numpy as np

        ids = [self.words.encode(t) for t in texts]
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
            m = mask[..., None].astype(np.float32)
            v = (made.reshape(len(part), wide, -1) * m).sum(1) / m.sum(1)
            v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
            for row, n in enumerate(part):
                out[n] = v[row].astype(np.float32).tobytes()
        return out


class App:
    def __init__(self, folder: str, model: PhoneModel | None = None) -> None:
        home = Path(folder)
        self.memory = Memory(home / "memory.db", key=load_key(home / "key"), embedder=model)
        # One file that is complete after every change, because the app saves the file and not single writes.
        self.memory.db.execute("PRAGMA journal_mode=DELETE")
        self.api = Api(self.memory, {})

    def warm_up(self) -> None:
        self.memory.index_missing()
        if self.memory.mind:
            self.memory.mind.warm_up()

    def call(self, method: str, address: str, body: str) -> str:
        url = urlsplit(address)
        if (method, url.path) not in self.api.routes:
            return json.dumps([404, {"error": "there is nothing at this address"}])
        given = json.loads(body) if method == "POST" else {k: v[-1] for k, v in parse_qs(url.query).items()}
        status, reply = self.api.respond(method, url.path, OWNER, given)
        return json.dumps([int(status), reply], ensure_ascii=False)
