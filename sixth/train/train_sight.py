"""Trains the small model that reads one line of text in a picture.

    python train/train_sight.py OUT.npz MINUTES lines1.npz lines2.npz ...

The last 1,000 lines of the first file are kept for the score. Needs jax and optax.
"""
import os, sys, time
import jax, jax.numpy as jnp, numpy as np, optax

CHARS = "".join(chr(c) for c in range(32, 127))
BUCKETS = [96, 192, 320, 448, 640, 896, 1408]
DILATION = [1, 2, 4, 1, 2, 4]
D = 160


def init(key):
    ks = iter(jax.random.split(key, 40))
    he = lambda shape, fan: jax.random.normal(next(ks), shape) * np.sqrt(2 / fan)
    p = {"c1": he((3, 3, 1, 16), 9), "b1": jnp.zeros(16), "c2": he((3, 3, 16, 32), 144), "b2": jnp.zeros(32),
         "c3": he((3, 3, 32, 64), 288), "b3": jnp.zeros(64), "in": he((3 * 64, D), 192), "bin": jnp.zeros(D)}
    for i in range(len(DILATION)):
        p[f"d{i}"] = he((7, 1, D), 7) * .7
        p[f"p{i}"] = he((D, D), D) * .3
        p[f"q{i}"] = jnp.zeros(D)
    p["out"] = he((D, len(CHARS) + 1), D) * .1
    p["bout"] = jnp.zeros(len(CHARS) + 1).at[0].set(1.)
    return p


def run(p, x):  # x: batch, 24, width, dark text = 1
    pool = lambda x, h, w: x.reshape(x.shape[0], x.shape[1] // h, h, x.shape[2] // w, w, x.shape[3]).max((2, 4))
    conv = lambda x, k, b: jax.nn.relu(jax.lax.conv_general_dilated(x, k, (1, 1), "SAME", dimension_numbers=("NHWC", "HWIO", "NHWC")) + b)
    x = pool(conv(x[..., None], p["c1"], p["b1"]), 2, 2)
    x = pool(conv(x, p["c2"], p["b2"]), 2, 1)
    x = pool(conv(x, p["c3"], p["b3"]), 2, 1)
    x = x.transpose(0, 2, 1, 3).reshape(x.shape[0], x.shape[2], -1)
    x = jax.nn.relu(x @ p["in"] + p["bin"])
    for i, d in enumerate(DILATION):
        # A depthwise convolution, written as shifts: ten times faster to train on a processor.
        z = jnp.pad(x, ((0, 0), (3 * d, 3 * d), (0, 0)))
        y = sum(z[:, k * d:k * d + x.shape[1]] * p[f"d{i}"][k, 0] for k in range(7))
        x = x + jax.nn.relu(y @ p[f"p{i}"] + p[f"q{i}"])
    return x @ p["out"] + p["bout"]


def read(files):
    pics, texts = [], []
    for f in files:
        d = np.load(f)
        o = np.concatenate([[0], np.cumsum(d["widths"])]); a = d["pics"]
        pics += [a[o[i]:o[i + 1]].T for i in range(len(o) - 1)]; texts += list(d["texts"])
    return pics, texts


def batch(pics, texts, ids, w):
    n = 200
    x = np.zeros((len(ids), 24, w), np.float32); y = np.zeros((len(ids), n), np.int32); xp = np.ones((len(ids), w // 2), np.float32); yp = np.ones((len(ids), n), np.float32)
    for k, i in enumerate(ids):
        a = pics[i]; x[k, :, :a.shape[1]] = a / 255.; xp[k, :(a.shape[1] + 1) // 2] = 0
        t = [ord(c) - 31 for c in texts[i]][:n]; y[k, :len(t)] = t; yp[k, :len(t)] = 0
    return x, xp, y, yp


def edits(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        diag, row[0] = row[0], i
        for j, z in enumerate(b, 1):
            diag, row[j] = row[j], min(diag + (x != z), row[j] + 1, row[j - 1] + 1)
    return row[-1]


def main():
    out, minutes = sys.argv[1], float(sys.argv[2])
    pics, texts = read(sys.argv[3:])
    first = len(np.load(sys.argv[3])["widths"])
    held = list(range(first - 1000, first)); train = [i for i in range(len(pics)) if not first - 1000 <= i < first]
    train = [i for i in train if pics[i].shape[1] // 2 > 1.3 * len(texts[i])]
    where = {w: [] for w in BUCKETS}
    for i in train: where[next(b for b in BUCKETS if pics[i].shape[1] <= b)].append(i)
    share = np.array([len(where[b]) for b in BUCKETS], float); share /= share.sum()
    p = init(jax.random.PRNGKey(0))
    if os.path.exists(out):  # goes on from an earlier run
        p = {k: jnp.asarray(v) for k, v in np.load(out).items()}
    began = time.time(); total = minutes * 60
    opt = optax.chain(optax.clip_by_global_norm(1.), optax.inject_hyperparams(optax.adamw)(learning_rate=1e-3, weight_decay=1e-4)); s = opt.init(p)

    @jax.jit
    def step(p, s, x, xp, y, yp, lr):
        s[1].hyperparams["learning_rate"] = lr
        loss = lambda p: jnp.mean(optax.ctc_loss(run(p, x), xp, y, yp) / jnp.maximum(1, (1 - yp).sum(1)))
        l, g = jax.value_and_grad(loss)(p)
        u, s = opt.update(g, s, p)
        return optax.apply_updates(p, u), s, l
    fwd = jax.jit(run)

    def score(p):
        bad = n = 0
        for w in BUCKETS:
            ids = [i for i in held if pics[i].shape[1] <= w and (w == BUCKETS[0] or pics[i].shape[1] > BUCKETS[BUCKETS.index(w) - 1])]
            for k in range(0, len(ids), 50):
                b = ids[k:k + 50]; b += [b[0]] * (50 - len(b)); x, xp, _, _ = batch(pics, texts, b, w)
                best = np.asarray(fwd(p, x)).argmax(-1)
                for r, i in enumerate(b[:len(ids) - k]):
                    q = [c for j, c in enumerate(best[r]) if xp[r, j] == 0 and c and (j == 0 or best[r][j - 1] != c)]
                    bad += edits("".join(chr(c + 31) for c in q), texts[i]); n += len(texts[i])
        return bad / n
    r = np.random.default_rng(int(began)); m = []; k = 0; said = began
    while time.time() - began < total:
        w = BUCKETS[r.choice(len(BUCKETS), p=share)]; ids = r.choice(where[w], max(8, 9216 // w))
        at = (time.time() - began) / total
        lr = 2e-3 * min(1, k / 300) * (.5 + .5 * np.cos(np.pi * at)) + 1e-5
        p, s, l = step(p, s, *batch(pics, texts, ids, w), lr); m.append(l); k += 1
        if time.time() - said > 60:
            print(f"{k} steps, {(time.time() - began) / 60:.0f} min, loss {np.mean(np.array(m)):.3f}, wrong letters {score(p):.3f}", flush=True); m = []; said = time.time()
            np.savez(out, **{a: np.asarray(b) for a, b in p.items()})
    print("wrong letters", score(p)); np.savez(out, **{a: np.asarray(b) for a, b in p.items()})


if __name__ == "__main__":
    main()
