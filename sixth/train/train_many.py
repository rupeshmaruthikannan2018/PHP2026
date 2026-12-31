"""Trains the reader for other languages. The word table stays as it is, so that
languages without training texts keep their place next to those that have some.

  python train/train_many.py package many many.npz --layers 6
"""
import argparse, json, pathlib, re, time
import jax, jax.numpy as jnp, numpy as np, onnx, optax
from onnx import numpy_helper
from tokenizers import Tokenizer, models, normalizers, pre_tokenizers, Regex
from train_reader import forward, LEN, D

PAD, UNKNOWN, FIRST, LAST = range(4)

def tokenizer(many):
    v = [tuple(x) for x in json.load(open(many / "pieces.json"))]; low = min(x[1] for x in v) - 10
    v = [(f"<{i}>", low) if i < 4 else x for i, x in enumerate(v)]
    t = Tokenizer(models.Unigram(v, unk_id=UNKNOWN)); t.normalizer = normalizers.Replace(Regex(r"\s+"), " ")
    t.pre_tokenizer = pre_tokenizers.Metaspace(replacement="▁", prepend_scheme="always"); return t

def base(path, layers):
    W = {i.name: numpy_helper.to_array(i) for i in onnx.load(str(path / "model_quantized.onnx")).graph.initializer}
    real = lambda n: (W[n + "_quantized"].astype(np.float32) - np.float32(W[n + "_zero_point"])) * W[n + "_scale"]
    dense = [n.removesuffix("_quantized") for n in W if n.startswith("onnx::MatMul") and n.endswith("_quantized")]
    dense.sort(key=lambda n: int(n.split("_")[-1])); assert len(dense) == 72
    p = {"pos": real("embeddings.position_embeddings.weight")[2:LEN + 2] + real("embeddings.token_type_embeddings.weight")[0],
         "n0": W["embeddings.LayerNorm.weight"], "b0": W["embeddings.LayerNorm.bias"], "head": np.zeros(384, np.float32), "bias": np.float32(-1), "layers": []}
    for i in range(layers):
        e = f"encoder.layer.{i}."; q, k, v, o, up, down = map(real, dense[6 * i:6 * i + 6])
        p["layers"].append({"q": q, "k": k, "v": v, "o": o, "up": up, "down": down, **{a: W[e + b] for a, b in dict(qb="attention.self.query.bias", kb="attention.self.key.bias", vb="attention.self.value.bias",
            ob="attention.output.dense.bias", n1="attention.output.LayerNorm.weight", b1="attention.output.LayerNorm.bias", upb="intermediate.dense.bias", downb="output.dense.bias", n2="output.LayerNorm.weight", b2="output.LayerNorm.bias").items()}})
    return jax.tree.map(lambda x: jnp.asarray(x, jnp.float32), p)

def windows(tok, text, spans=()):
    e = tok.encode(text, add_special_tokens=False); ids, off = e.ids, e.offsets
    y = [any(a < s[1] and b > s[0] for s in spans) for a, b in off]
    for i in range(0, max(1, len(ids) - 63 if len(ids) > 126 else 1), 63):
        yield [FIRST] + ids[i:i + 126] + [LAST], [0] + y[i:i + 126] + [0], off[i:i + 126]

split = lambda s: re.sub(r"[-_./ ]+", " ", re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)).strip().lower()
def tools():
    """Names and descriptions, and whether the work is hard to undo."""
    out = []
    for l in open(D / "lasting.txt"):
        if l[0] != "#": y, n, d, _ = l.rstrip("\n").split("|"); out.append((split(n), d, int(y)))
    return out

def words(many): z = np.load(many / "words.npz"); return jnp.asarray(z["small"] * z["scale"][:, None])
def pad(rows, size): return np.array([r + [0] * (size - len(r)) for r in rows], np.int32)
def score(p, E, tok, text):
    r = list(windows(tok, text)); ids = pad([x[0] for x in r], 128); z = np.asarray(look(p, E, ids)); best = np.zeros(max(1, len(tok.encode(text, add_special_tokens=False).ids))) - 99
    for i, x in enumerate(r): n = len(x[0]) - 2; best[i * 63:i * 63 + n] = np.maximum(best[i * 63:i * 63 + n], z[i, 1:n + 1])
    q = 1 / (1 + np.exp(-best)); k = min(6, len(q)); return max(q[i:i + k].mean() for i in range(len(q) - k + 1))
    x = forward({**p, "word": E, "head": jnp.eye(384), "bias": 0.}, ids, ids > 0); m = (ids > 0)[..., None]; return (x * m).sum(1) / m.sum(1) @ p["tool"] + p["toolb"]
look = jax.jit(lambda p, E, ids: forward({**p, "word": E}, ids, ids > 0))

if __name__ == "__main__":
    A = argparse.ArgumentParser(); A.add_argument("base", type=pathlib.Path); A.add_argument("many", type=pathlib.Path); A.add_argument("out"); A.add_argument("--layers", type=int, default=6)
    A.add_argument("--steps", type=int, default=1200); A.add_argument("--batch", type=int, default=24); A.add_argument("--lr", type=float, default=1.5e-4); A.add_argument("--start", default=""); A.add_argument("--seed", type=int, default=0); a = A.parse_args()
    tok = tokenizer(a.many); E = words(a.many); p = base(a.base, a.layers); R = np.random.default_rng(a.seed)
    if a.start: z = np.load(a.start); assert len(z.files) == len(jax.tree.leaves(p)); p = jax.tree.unflatten(jax.tree.structure(p), [jnp.asarray(z[f"a{i}"]) for i in range(len(z.files))])
    rows = [w[:2] for l in open(a.many / "tags.jsonl") for r in [json.loads(l)] for w in windows(tok, r["t"], r["s"])]
    size = lambda r: next(s for s in (32, 64, 128) if len(r[0]) <= s)
    by = {s: [r for r in rows if size(r) == s] for s in (32, 64, 128)}; print({k: len(v) for k, v in by.items()}, flush=True)
    opt = optax.chain(optax.clip_by_global_norm(1.), optax.adamw(optax.warmup_cosine_decay_schedule(0, a.lr, a.steps // 10, a.steps, a.lr / 50), weight_decay=.01)); st = opt.init(p)
    @jax.jit
    def step(p, st, ids, mask, y, key):
        def loss(p):
            z = forward({**p, "word": E}, ids, mask, key); m = mask & (ids != FIRST) & (ids != LAST)
            l = optax.sigmoid_binary_cross_entropy(z, y * .98 + .01)
            return ((l * m).sum(1) / jnp.sqrt(m.sum(1) + 1.)).mean() / 4
        v, g = jax.value_and_grad(loss)(p); u, st = opt.update(g, st, p); return optax.apply_updates(p, u), st, v
    def batches():
        while True:
            q = []
            for s, l in by.items():
                n = a.batch * 128 // s if s > 32 else a.batch * 3; o = R.permutation(len(l)); q += [(s, [l[i] for i in o[k:k + n]]) for k in range(0, len(l) - n + 1, n)]
            for i in R.permutation(len(q)): yield q[i]
    t, avg = time.time(), 0
    for i, (s, b) in enumerate(batches()):
        if i == a.steps: break
        ids = pad([r[0] for r in b], s); y = pad([[int(v) for v in r[1]] for r in b], s)
        p, st, v = step(p, st, ids, ids > 0, y, jax.random.fold_in(jax.random.key(a.seed), i)); avg = .98 * avg + .02 * float(v)
        if i % 50 == 49: print(i + 1, round(avg / (1 - .98 ** (i + 1)), 4), f"{time.time() - t:.0f}s", flush=True)
        if i % 300 == 299 or i == a.steps - 1: np.savez(a.out, **{f"a{k}": np.asarray(x) for k, x in enumerate(jax.tree.leaves(p))})
