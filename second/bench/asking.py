"""Makes second_memory/asking.f16: how to turn the vector of a question towards the notes that answer it.

The small model puts "what illness do I have" near other questions and other notes about having something. From the pairs
in pairs.txt a small correction W is learned, so that q + qW lies closer to the right note than to all others. It is applied
to questions only, so stored vectors stay valid. W is kept small by a penalty.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np

from second_memory import meaning
from second_memory.dense import SmallModel
from second_memory.understand import examples

PENALTY, HEAT = 0.1, 0.07  # the penalty was chosen by leaving out a quarter of the pairs at a time


def learn(q: np.ndarray, notes: np.ndarray, other: np.ndarray, same: np.ndarray, steps: int = 300) -> np.ndarray:
    everything = np.concatenate([notes, other])
    hide = np.concatenate([same & ~np.eye(len(q), dtype=bool), np.zeros((len(q), len(other)), dtype=bool)], axis=1)
    w = before = np.zeros((q.shape[1], q.shape[1]))
    for n in range(steps):
        ahead = w + n / (n + 3) * (w - before)
        s = (q + q @ ahead) @ everything.T / HEAT
        s[hide] = -1e9  # another answer to the same question is not a wrong one
        p = np.exp(s - s.max(1, keepdims=True))
        p /= p.sum(1, keepdims=True)
        p[np.arange(len(q)), np.arange(len(q))] -= 1
        slope = q.T @ (p @ everything) / HEAT / len(q) + PENALTY * ahead
        w, before = ahead - 0.5 * HEAT * slope, w
    return w


def main() -> None:
    pairs = [x.split(" | ") for x in (Path(__file__).parent / "pairs.txt").read_text(encoding="utf-8").splitlines()]
    model = SmallModel(os.environ["SECOND_MODEL"])

    def vectors(texts: list[str]) -> np.ndarray:
        return np.stack([np.frombuffer(v, np.float32) for v in model.embed(texts)]).astype(np.float64)

    asked = [q for q, _ in pairs]
    same = np.array([[a == b for b in asked] for a in asked])
    w = learn(vectors(asked), vectors([n for _, n in pairs]),
              vectors([t for name in ("passing", "lasting", "tells") for t in examples()[name]]), same)
    (Path(meaning.__file__).parent / "asking.f16").write_bytes(w.astype(np.float16).tobytes())


if __name__ == "__main__":
    main()
