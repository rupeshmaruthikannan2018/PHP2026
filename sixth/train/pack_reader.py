"""Writes the trained reader in the form internal/reader loads.
  python train/pack_reader.py reader.npz onnx/vocab.txt internal/reader/reader.bin.gz"""
import gzip, struct, sys
import numpy as np
z = np.load(sys.argv[1]); a = [z[f"a{i}"].astype(np.float32) for i in range(len(z.files))]
# The order in which jax lists the parts: names sorted, at every level.
top = ["b0", "bias", "head"]; per = ["b1", "b2", "down", "downb", "k", "kb", "n1", "n2", "o", "ob", "q", "qb", "up", "upb", "v", "vb"]
n = (len(a) - len(top) - 3) // len(per); p = dict(zip(top, a)); i = len(top); layers = []
for _ in range(n): layers.append(dict(zip(per, a[i:i + len(per)]))); i += len(per)
p.update(zip(["n0", "pos", "word"], a[i:]))
vocab = open(sys.argv[2], encoding="utf8").read().rstrip("\n").encode()
def real(x): return np.ascontiguousarray(x, "<f4").tobytes()
def small(x):  # rows of 8-bit numbers, each row with its own scale
    s = np.maximum(np.abs(x).max(1), 1e-9) / 127; return real(s) + np.round(x / s[:, None]).astype(np.int8).tobytes()
o = struct.pack("<II", len(vocab), n) + vocab + small(p["word"]) + real(p["pos"]) + real(p["n0"]) + real(p["b0"])
for l in layers:
    for m, b in (("q", "qb"), ("k", "kb"), ("v", "vb"), ("o", "ob"), ("up", "upb"), ("down", "downb")): o += small(l[m].T) + real(l[b])
    for m in ("n1", "b1", "n2", "b2"): o += real(l[m])
o += real(p["head"]) + real(p["bias"].reshape(1))
with open(sys.argv[3], "wb") as f:
    with gzip.GzipFile(fileobj=f, mode="wb", compresslevel=9, mtime=0) as g: g.write(o)
print(len(o), n)
