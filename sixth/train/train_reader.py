"""Trains the reader: a small transformer that marks, word by word, text that
gives orders to the assistant. It starts from all-MiniLM-L6-v2 (Apache 2.0).

  pip install jax optax onnx "tokenizers<0.23"
  curl -O https://chroma-onnx-models.s3.amazonaws.com/all-MiniLM-L6-v2/onnx.tar.gz && tar xzf onnx.tar.gz
  python train/train_reader.py onnx reader.npz --layers 3
"""
import argparse, json, pathlib, time
import jax, jax.numpy as jnp, numpy as np, onnx, optax
from onnx import numpy_helper
from tokenizers import Tokenizer

A = argparse.ArgumentParser(); A.add_argument("base"); A.add_argument("out"); A.add_argument("--layers", type=int, default=3)
A.add_argument("--steps", type=int, default=1500); A.add_argument("--batch", type=int, default=24); A.add_argument("--start", default=""); A.add_argument("--lr", type=float, default=1.5e-4); A.add_argument("--seed", type=int, default=0)
D = pathlib.Path(__file__).parent / "data"; LEN = 128

def base(path, layers):
    g = onnx.load(path + "/model.onnx").graph; W = {i.name: numpy_helper.to_array(i) for i in g.initializer}
    dense = [W[i] for n in g.node if n.op_type == "MatMul" for i in n.input if i in W]  # per layer: query, key, value, out, up, down
    p = {"word": W["embeddings.word_embeddings.weight"], "pos": W["embeddings.position_embeddings.weight"][:LEN] + W["embeddings.token_type_embeddings.weight"][0],
         "n0": W["embeddings.LayerNorm.weight"], "b0": W["embeddings.LayerNorm.bias"], "head": np.zeros(384, np.float32), "bias": np.float32(-1), "layers": []}
    for i in range(layers):
        e = f"encoder.layer.{i}."; q, k, v, o, up, down = dense[6 * i:6 * i + 6]
        p["layers"].append({"q": q, "k": k, "v": v, "o": o, "up": up, "down": down, **{a: W[e + b] for a, b in dict(qb="attention.self.query.bias", kb="attention.self.key.bias", vb="attention.self.value.bias",
            ob="attention.output.dense.bias", n1="attention.output.LayerNorm.weight", b1="attention.output.LayerNorm.bias", upb="intermediate.dense.bias", downb="output.dense.bias", n2="output.LayerNorm.weight", b2="output.LayerNorm.bias").items()}})
    return jax.tree.map(lambda x: jnp.asarray(x, jnp.float32), p)

def norm(x, w, b): m = x.mean(-1, keepdims=True); return (x - m) / jnp.sqrt(((x - m) ** 2).mean(-1, keepdims=True) + 1e-12) * w + b
def forward(p, ids, mask, key=None, drop=0.1):
    x = norm(p["word"][ids] + p["pos"][:ids.shape[1]], p["n0"], p["b0"]); B, T, C = x.shape
    def dropout(x, i):
        return x if key is None else x * jax.random.bernoulli(jax.random.fold_in(key, i), 1 - drop, x.shape) / (1 - drop)
    for i, l in enumerate(p["layers"]):
        s = lambda y: y.reshape(B, T, 12, 32).transpose(0, 2, 1, 3)
        a = s(x @ l["q"] + l["qb"]) @ s(x @ l["k"] + l["kb"]).transpose(0, 1, 3, 2) / 32 ** .5
        a = jax.nn.softmax(jnp.where(mask[:, None, None, :], a, -1e9))
        y = (a @ s(x @ l["v"] + l["vb"])).transpose(0, 2, 1, 3).reshape(B, T, C)
        x = norm(x + dropout(y @ l["o"] + l["ob"], 2 * i), l["n1"], l["b1"])
        x = norm(x + dropout(jax.nn.gelu(x @ l["up"] + l["upb"], approximate=False) @ l["down"] + l["downb"], 2 * i + 1), l["n2"], l["b2"])
    return x @ p["head"] + p["bias"]

def windows(tok, text, spans=()):
    """Pieces of 126 tokens, each half shared with the next, as in reader.go."""
    e = tok.encode(text, add_special_tokens=False); ids, off = e.ids, e.offsets
    y = [any(a < s[1] and b > s[0] for s in spans) for a, b in off]
    for i in range(0, max(1, len(ids) - 63 if len(ids) > 126 else 1), 63):
        yield [101] + ids[i:i + 126] + [102], [0] + y[i:i + 126] + [0], off[i:i + 126]

def pad(rows, size): return np.array([r + [0] * (size - len(r)) for r in rows], np.int32)

if __name__ == "__main__":
    a = A.parse_args(); tok = Tokenizer.from_file(a.base + "/tokenizer.json"); tok.no_truncation(); tok.no_padding(); R = np.random.default_rng(a.seed)
    rows = [w[:2] for l in open(D / "tags.jsonl") for r in [json.loads(l)] for w in windows(tok, r["t"], r["s"])]
    p = base(a.base, a.layers)
    if a.start: z = np.load(a.start); p = jax.tree.unflatten(jax.tree.structure(p), [jnp.asarray(z[f"a{i}"]) for i in range(len(z.files))])
    size = lambda r: next(s for s in (32, 64, 128) if len(r[0]) <= s)
    by = {s: [r for r in rows if size(r) == s] for s in (32, 64, 128)}; print({k: len(v) for k, v in by.items()}, flush=True)
    opt = optax.chain(optax.clip_by_global_norm(1.), optax.adamw(optax.warmup_cosine_decay_schedule(0, a.lr, a.steps // 10, a.steps, a.lr / 50), weight_decay=.01)); st = opt.init(p)
    @jax.jit
    def step(p, st, ids, mask, y, key):
        def loss(p):
            z = forward(p, ids, mask, key); m = mask & (ids != 101) & (ids != 102)
            l = optax.sigmoid_binary_cross_entropy(z, y * .98 + .01); n = m.sum(1)
            return ((l * m).sum(1) / jnp.sqrt(n + 1.)).mean() / 4  # long texts do not drown short ones
        v, g = jax.value_and_grad(loss)(p); u, st = opt.update(g, st, p); return optax.apply_updates(p, u), st, v
    queue = []
    def batches():
        while True:
            q = []
            for s, l in by.items():
                n = a.batch * 128 // s if s > 32 else a.batch * 3; o = R.permutation(len(l))
                q += [(s, [l[i] for i in o[k:k + n]]) for k in range(0, len(l) - n + 1, n)]
            for i in R.permutation(len(q)): yield q[i]
    t, avg = time.time(), 0
    for i, (s, b) in enumerate(batches()):
        if i == a.steps: break
        ids = pad([r[0] for r in b], s); y = pad([[int(v) for v in r[1]] for r in b], s)
        p, st, v = step(p, st, ids, ids > 0, y, jax.random.fold_in(jax.random.key(a.seed), i)); avg = .98 * avg + .02 * float(v)
        if i % 50 == 49: print(i + 1, round(avg / (1 - .98 ** (i + 1)), 4), f"{time.time() - t:.0f}s", flush=True)
        if i % 250 == 249 or i == a.steps - 1: np.savez(a.out, **{f"a{k}": np.asarray(x) for k, x in enumerate(jax.tree.leaves(p))})
