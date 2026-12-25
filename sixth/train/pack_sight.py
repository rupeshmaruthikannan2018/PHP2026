"""Writes the model of train_sight.py in the form that internal/sight reads.

    python train/pack_sight.py sight.npz internal/sight/sight.bin.gz
"""
import gzip, sys
import numpy as np
from train_sight import DILATION, D

p = np.load(sys.argv[1])
parts = [np.array([D, len(DILATION)])]
for i in "123":
    parts += [p["c" + i].transpose(3, 0, 1, 2), p["b" + i]]
parts += [p["in"].T, p["bin"]]
for i, d in enumerate(DILATION):
    parts += [np.array([d]), p[f"d{i}"][:, 0], p[f"p{i}"].T, p[f"q{i}"]]
parts += [p["out"].T, p["bout"]]
raw = b"".join(np.asarray(a, "<f4").tobytes() for a in parts)
with gzip.GzipFile(sys.argv[2], "wb", 9, mtime=0) as f:
    f.write(raw)
print(len(raw) // 4, "weights")
