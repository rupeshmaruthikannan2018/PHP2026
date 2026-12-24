"""Optional meaning-based search with the all-MiniLM-L6-v2 model, run locally on the CPU.

Needs ``pip install onnxruntime tokenizers numpy`` and a folder with ``model.onnx`` and
``tokenizer.json``. ``download`` fetches the public ONNX build that Chroma publishes and checks its
SHA-256 before unpacking.
"""

from __future__ import annotations

import hashlib
import io
import tarfile
import urllib.request
from pathlib import Path
from typing import Any

URL = "https://chroma-onnx-models.s3.amazonaws.com/all-MiniLM-L6-v2/onnx.tar.gz"
SHA256 = "913d7300ceae3b2dbc2c50d1de4baacab4be7b9380491c27fab7418616a16ec3"


def download(folder: Path) -> Path:
    if (folder / "model.onnx").exists():
        return folder
    with urllib.request.urlopen(URL, timeout=120) as r:  # noqa: S310 - fixed https address
        data = r.read()
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("the downloaded model does not match its known fingerprint")
    folder.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for name in ("tokenizer.json", "model.onnx"):
            member = tar.extractfile(f"onnx/{name}")
            assert member is not None
            (folder / name).write_bytes(member.read())
    return folder


class MiniLM:
    dim = 384

    def __init__(self, folder: str | Path, batch: int = 32, threads: int = 0) -> None:
        import numpy
        import onnxruntime
        from tokenizers import Tokenizer

        self.np: Any = numpy
        self.batch = batch
        self.tokenizer = Tokenizer.from_file(str(Path(folder) / "tokenizer.json"))
        self.tokenizer.enable_truncation(256)
        self.tokenizer.enable_padding()
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = threads  # 0 uses every core; give 1 when several processes run side by side
        self.session = onnxruntime.InferenceSession(str(Path(folder) / "model.onnx"), options,
                                                    providers=["CPUExecutionProvider"])

    def embed(self, texts: list[str]) -> list[bytes]:
        """One unit-length float32 vector per text, as raw bytes."""
        np = self.np
        out: list[bytes] = [b""] * len(texts)
        order = sorted(range(len(texts)), key=lambda n: len(texts[n]))  # texts of like length waste no padding
        for start in range(0, len(texts), self.batch):
            part = order[start : start + self.batch]
            enc = self.tokenizer.encode_batch([texts[n] for n in part])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
            hidden = self.session.run(None, {"input_ids": ids, "attention_mask": mask,
                                             "token_type_ids": np.zeros_like(ids)})[0]
            m = mask[..., None].astype(np.float32)
            v = (hidden * m).sum(1) / np.maximum(m.sum(1), 1e-9)
            v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)
            for n, row in zip(part, v, strict=True):
                out[n] = row.astype(np.float32).tobytes()
        return out
