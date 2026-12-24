"""Makes second_memory/centres.f32: how far the small model moves a whole writing system away from English.

The first row is the average of many ordinary English sentences and is kept. Every other row adds the distance between
the same ten sentences in English and in that writing system (voices.json).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np

from second_memory import meaning
from second_memory.dense import SmallModel


def main() -> None:
    file = Path(meaning.__file__).parent / "centres.f32"
    first = np.frombuffer(file.read_bytes(), dtype=np.float32)[:384]
    model = SmallModel(os.environ["SECOND_MODEL"])
    model.middles = np.zeros((len(meaning.WRITINGS), 384), dtype=np.float32)
    voices = json.loads((Path(__file__).parent / "voices.json").read_text(encoding="utf-8"))
    mean = {w: np.stack([np.frombuffer(v, np.float32) for v in model.embed(voices[w])]).mean(0) for w in meaning.WRITINGS}
    file.write_bytes(np.stack([first + mean[w] - mean["LATIN"] for w in meaning.WRITINGS]).astype(np.float32).tobytes())


if __name__ == "__main__":
    main()
