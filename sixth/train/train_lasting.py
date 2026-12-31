"""Trains a small model of its own to tell which tools do work that is hard to
undo. Taught to the reader itself, it made the reading of texts worse. It shares
the reader's word table, which neither of them changes.

  python train/train_lasting.py package many lasting.npz [--fold 0]

Two runs with other seeds do not agree on every tool. The mean of their weights,
trained a little longer, is steadier: --start first.npz second.npz --steps 300 --lr 3e-5
"""
from train_many import *

def undo(p, E, ids, key=None):  # the mean over all tokens of a tool's text
    x = forward({**p, "word": E, "head": jnp.eye(384), "bias": 0.}, ids, ids > 0, key); m = (ids > 0)[..., None]; return (x * m).sum(1) / m.sum(1) @ p["tool"] + p["toolb"]

A = argparse.ArgumentParser(); A.add_argument("base", type=pathlib.Path); A.add_argument("many", type=pathlib.Path); A.add_argument("out")
A.add_argument("--steps", type=int, default=480); A.add_argument("--lr", type=float, default=6e-5); A.add_argument("--fold", type=int, default=-1, help="keep this fifth of the tools for a test"); A.add_argument("--start", nargs="*", default=[], help="go on from the mean of these"); A.add_argument("--seed", type=int, default=0); a = A.parse_args()
tok = tokenizer(a.many); E = words(a.many); p = base(a.base, 6); p = {k: v for k, v in p.items() if k not in ("head", "bias")} | {"tool": jnp.zeros(384), "toolb": jnp.float32(0)}; R = np.random.default_rng(a.seed)
if a.start: z = [np.load(f) for f in a.start]; p = jax.tree.unflatten(jax.tree.structure(p), [jnp.asarray(np.mean([x[f"a{i}"] for x in z], 0)) for i in range(len(z[0].files))])
job = tools(); held = [x for i, x in enumerate(job) if i % 5 == a.fold]; job = [x for i, x in enumerate(job) if i % 5 != a.fold]
coded = lambda t: [FIRST] + tok.encode(t, add_special_tokens=False).ids[:30] + [LAST]
def row(x):
    n, d, _ = x; r = R.random()
    if r < .15: n = R.choice(["linear", "acme", "my", "api", "app", "v2", "mcp", "shop"]) + " " + n
    return coded(d if d and r > .85 else n if not d or .15 < r < .4 else n + ". " + d)
opt = optax.chain(optax.clip_by_global_norm(1.), optax.adamw(optax.warmup_cosine_decay_schedule(0, a.lr, a.steps // 10, a.steps, a.lr / 50), weight_decay=.05)); st = opt.init(p)
@jax.jit
def step(p, st, ids, y, key):
    v, g = jax.value_and_grad(lambda p: optax.sigmoid_binary_cross_entropy(undo(p, E, ids, key), y * .94 + .03).mean())(p); u, st = opt.update(g, st, p); return optax.apply_updates(p, u), st, v
t, avg = time.time(), 0
for i in range(a.steps):
    b = [job[k] for k in R.integers(0, len(job), 48)]
    p, st, v = step(p, st, pad([row(x) for x in b], 32), np.array([x[2] for x in b], np.float32), jax.random.key(a.seed * 10000 + i)); avg = .95 * avg + .05 * float(v)
    if i % 60 == 59: print(i + 1, round(avg / (1 - .95 ** (i + 1)), 3), f"{time.time() - t:.0f}s", flush=True)
np.savez(a.out, **{f"a{k}": np.asarray(x) for k, x in enumerate(jax.tree.leaves(p))})
if held:
    z = np.asarray(undo(p, E, pad([coded(x[0] + (". " + x[1] if x[1] else "")) for x in held], 32))); y = np.array([x[2] for x in held]); print("right:", ((z > 0) == y).mean(), [x[0] for x, v in zip(held, z) if (v > 0) != x[2]])
