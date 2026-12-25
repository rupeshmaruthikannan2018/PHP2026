"""Writes the reader for other languages in the form internal/reader loads.
  python train/pack_many.py many.npz many/ internal/reader/many.bin.gz
  python train/pack_many.py lasting.npz many/ internal/reader/lasting.bin.gz    without the word table, which it shares"""
import gzip, json, pathlib, struct, sys
import numpy as np
z = np.load(sys.argv[1]); a = [z[f"a{i}"].astype(np.float32) for i in range(len(z.files))]; many = pathlib.Path(sys.argv[2]); alone = a[1].ndim == 1  # the one for tools has no bias in second place
top = ["b0"] if alone else ["b0", "bias", "head"]; per = ["b1", "b2", "down", "downb", "k", "kb", "n1", "n2", "o", "ob", "q", "qb", "up", "upb", "v", "vb"]; end = ["n0", "pos", "tool", "toolb"] if alone else ["n0", "pos"]  # as jax sorts them
n = (len(a) - len(top) - len(end)) // len(per); p = dict(zip(top, a)); i = len(top); layers = []
for _ in range(n): layers.append(dict(zip(per, a[i:i + len(per)]))); i += len(per)
p.update(zip(end, a[i:])); w = np.load(many / "words.npz")
pieces = "\n".join(x[0] for x in json.load(open(many / "pieces.json"))).encode(); scores = np.array([x[1] for x in json.load(open(many / "pieces.json"))], np.float32)
def real(x): return np.ascontiguousarray(x, "<f4").tobytes()
def small(x): s = np.maximum(np.abs(x).max(1), 1e-9) / 127; return real(s) + np.round(x / s[:, None]).astype(np.int8).tobytes()
half = (w["small"] + 8).astype(np.uint8)
o = b"" if alone else struct.pack("<II", len(pieces), n) + pieces + real(scores) + real(w["scale"]) + (half[:, ::2] | half[:, 1::2] << 4).tobytes()
o += real(p["pos"]) + real(p["n0"]) + real(p["b0"])
for l in layers:
    for m, b in (("q", "qb"), ("k", "kb"), ("v", "vb"), ("o", "ob"), ("up", "upb"), ("down", "downb")): o += small(l[m].T) + real(l[b])
    for m in ("n1", "b1", "n2", "b2"): o += real(l[m])
h, b = ("tool", "toolb") if alone else ("head", "bias"); o += real(p[h]) + real(p[b].reshape(1))
with open(sys.argv[3], "wb") as f:
    with gzip.GzipFile(fileobj=f, mode="wb", compresslevel=9, mtime=0) as g: g.write(o)
print(len(o), n, len(scores))
