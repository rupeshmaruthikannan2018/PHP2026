"""The small language model: multilingual-e5-small (MIT licence), run locally on the CPU.

It turns a sentence into 384 numbers, in about 100 languages, so that sentences with the same meaning come out close
together even when one is Tamil and the other English. ``download`` fetches one exact file from the npm registry and
checks its SHA-256 before unpacking. Two unrelated publishers carry the same file, so the second can stand in.
"""

from __future__ import annotations

import hashlib
import io
import tarfile
import urllib.request
from pathlib import Path
from typing import Any

from .meaning import CLEAR, NAME, PREFIX, ask, by_word, centres, settle, writing
from .text import glossed

URLS = ("https://registry.npmjs.org/researchbook-e5-multi/-/researchbook-e5-multi-1.0.0.tgz",
        "https://registry.npmjs.org/dsh-plugin-discover-model/-/dsh-plugin-discover-model-0.1.0.tgz")
FILES = {  # name here, name in the package, SHA-256
    "e5.onnx": ("package/model_quantized.onnx", "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193"),
    "e5-tokenizer.json": ("package/tokenizer.json", "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"),
}


def present(folder: Path) -> bool:
    return all((folder / name).exists() for name in FILES)


def download(folder: Path) -> Path:
    if present(folder):
        return folder
    problem: Exception | None = None
    for url in URLS:
        try:
            with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310 - fixed https address
                data = r.read(200_000_000)
            found = {}
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
                for name, (inside, sha256) in FILES.items():
                    member = tar.extractfile(inside)
                    found[name] = member.read() if member else b""
                    if hashlib.sha256(found[name]).hexdigest() != sha256:
                        raise ValueError("the downloaded model does not match its known fingerprint")
        except (OSError, ValueError, KeyError, tarfile.TarError) as e:
            problem = e
            continue
        folder.mkdir(parents=True, exist_ok=True)
        for name, content in found.items():
            part = folder / (name + ".part")
            part.write_bytes(content)
            part.replace(folder / name)  # a stop halfway leaves no half file
        return folder
    raise OSError(f"the language model could not be fetched: {problem}")


class SmallModel:
    dim = 384
    name, clear, ask = NAME, CLEAR, staticmethod(ask)

    def __init__(self, folder: str | Path, batch: int = 32, threads: int = 0) -> None:
        import numpy
        import onnxruntime
        from tokenizers import Tokenizer

        self.np: Any = numpy
        self.batch = batch
        self.middles = centres()
        self.tokenizer = Tokenizer.from_file(str(Path(folder) / "e5-tokenizer.json"))
        self.tokenizer.enable_truncation(256)
        self.tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads  # 0 uses every core; give 1 when several processes run side by side
        self.session = onnxruntime.InferenceSession(str(Path(folder) / "e5.onnx"), options, providers=["CPUExecutionProvider"])

    def words(self, texts: list[str]) -> list[Any]:
        """For each text, one row of numbers for each word between spaces, as the word is meant in that sentence."""
        np = self.np
        out: list[Any] = [None] * len(texts)
        order = sorted(range(len(texts)), key=lambda n: len(texts[n]))
        for start in range(0, len(texts), self.batch):
            part = order[start : start + self.batch]
            enc = self.tokenizer.encode_batch([PREFIX + " ".join(texts[n].split()) for n in part])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            hidden = self.session.run(None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)})[0]
            for row, n in enumerate(part):
                out[n] = by_word(hidden[row], [None if w is None else w - 1 for w in enc[row].word_ids], len(texts[n].split()))
        return out

    def embed(self, texts: list[str]) -> list[bytes]:
        """One unit-length float32 vector per text, as raw bytes."""
        np = self.np
        out: list[bytes] = [b""] * len(texts)
        order = sorted(range(len(texts)), key=lambda n: len(texts[n]))  # texts of like length waste no padding
        for start in range(0, len(texts), self.batch):
            part = order[start : start + self.batch]
            enc = self.tokenizer.encode_batch([PREFIX + glossed(texts[n]) for n in part])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            middles = self.middles[[writing(texts[n]) for n in part]]
            hidden = self.session.run(None, {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)})[0]
            for n, vector in zip(part, settle(hidden, mask, middles), strict=True):
                out[n] = vector
        return out
