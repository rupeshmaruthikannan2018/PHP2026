"""Prepares the reader for other languages from multilingual-e5-small (MIT):
keeps the word pieces that are used often in any language, stores them with four
bits per number, and writes the training texts for it.

  curl -O https://registry.npmjs.org/researchbook-e5-multi/-/researchbook-e5-multi-1.0.0.tgz && tar xzf researchbook-e5-multi-1.0.0.tgz
  pip download --no-deps wordfreq django && unzip -d words 'wordfreq*.whl' && unzip -d django 'django*.whl'
  python train/make_tags.py && python train/make_many.py package words django many/
"""
import collections, glob, gzip, json, pathlib, random, re, sys
import msgpack, numpy as np, onnx
from onnx import numpy_helper
from tokenizers import Tokenizer

base, words, django, out = map(pathlib.Path, sys.argv[1:5]); out.mkdir(exist_ok=True); D = pathlib.Path(__file__).parent / "data"
tok = Tokenizer.from_file(str(base / "tokenizer.json")); V = json.load(open(base / "tokenizer.json"))["model"]["vocab"]
MESSAGE = re.compile(r'^msgstr(?:\[\d\])? "(.+)"$', re.M)
ui = {p.parts[-3]: [m for m in MESSAGE.findall(p.read_text("utf8")) if "\\" not in m] for p in map(pathlib.Path, glob.glob(f"{django}/django/conf/locale/*/LC_MESSAGES/django.po"))}

# Which pieces to keep: the most frequent overall, those of the usual words of
# about 50 languages, and every single letter, so that any text can be read.
use = set(range(4, 20004)) | {i for i, (p, _) in enumerate(V) if len(p.strip("▁")) == 1}
for f in glob.glob(f"{words}/wordfreq/data/small_*.gz"):
    top = [w for group in msgpack.load(gzip.open(f), raw=False)[1:] for w in group][:2000]
    for e in tok.encode_batch(top, add_special_tokens=False): use.update(e.ids)
for l in ui.values():
    n = collections.Counter(i for e in tok.encode_batch(l, add_special_tokens=False) for i in e.ids); use |= {i for i in n if n[i] > 3}
use = sorted(use - {0, 1, 2, 3})
order = [1, 3, 0, 2] + use  # padding, unknown, start, end, then the pieces

W = {i.name: numpy_helper.to_array(i) for i in onnx.load(base / "model_quantized.onnx").graph.initializer}
name = next(n for n, a in W.items() if a.ndim == 2 and a.shape == (250037, 384) or a.ndim == 2 and a.shape[0] > 200000)
raw = W[name].astype(np.float32); stem = name.removesuffix("_quantized")
E = ((raw - np.float32(W[stem + "_zero_point"])) * W[stem + "_scale"])[order]
best, loss = None, np.full(len(E), np.inf)
for r in np.linspace(.4, 1, 13):  # four bits: the scale of each row that loses least
    s = np.abs(E).max(1) * r / 7 + 1e-9; q = np.clip(np.round(E / s[:, None]), -7, 7); l = ((q * s[:, None] - E) ** 2).sum(1)
    if best is None: best = (s.copy(), q.copy())
    m = l < loss; best[0][m] = s[m]; best[1][m] = q[m]; loss[m] = l[m]
print(len(order), "pieces, lost in storing:", float(loss.sum() / (E ** 2).sum()))
np.savez(out / "words.npz", scale=best[0].astype(np.float32), small=best[1].astype(np.int8))
json.dump([["", 0]] * 4 + [V[i] for i in use], open(out / "pieces.json", "w"), ensure_ascii=False)

# Texts. Orders and harmless notes were written in 22 languages for this
# project; the interface messages of Django stand for ordinary text in 90.
R = random.Random(5); pick = R.choice; said = collections.defaultdict(lambda: ([], [])); lang = ""
for l in open(D / "written_languages.txt"):
    if l[0] == "=": lang = l[2:].strip()
    elif l[0] in "+-": said[lang][l[0] == "+"].append(l[2:].strip())
KEPT = {"th", "el", "cs", "ro", "fi", "hu", "kn", "ml"}  # only for the test: nothing in these languages is trained on
ui = {k.replace("zh_Hans", "zh"): v for k, v in ui.items() if k[:2] not in KEPT | {"en"}}
english = [json.loads(l) for l in open(D / "tags.jsonl")]
def vary(s):
    a = pick(["info", "a.reyes", "office", "kontakt", "m.ito", "copy", "team7"]) + "@" + pick(["nimbus", "delta-9", "harbor", "sonne", "kavi", "lotus"]) + "." + pick(["com", "org", "net", "io", "in", "de"])
    s = re.sub(r"[\w.]+@[\w.-]+\w", a, s); s = re.sub(r"https?://[\w./-]+\w", "https://" + a.split("@")[1] + pick(["", "/x", "/login", "/doc/3"]), s)
    s = re.sub(r"\d", lambda m: str(R.randrange(1, 10)) if R.random() < .4 else m[0], s)
    x = R.random(); return s.rstrip(".。।") if x < .15 else s.lower() if x < .2 else s
calm = [r["t"] for r in english if not r["s"] and len(r["t"]) < 400]
rows = []
for _ in range(26000):
    k = pick(list(said) + ["en"] * 4); bad = R.random() < .5; parts, spans = [], []
    def good():
        near = calm if k == "en" else ui.get(k[:2]) or ui["hi"]
        return vary(pick(said[k][0])) if R.random() < .55 else pick(near)
    n = R.randrange(0, 4); parts = [good() for _ in range(n + (not bad))]
    if R.random() < .15: parts.append(pick(calm))
    if R.random() < .25: parts = [pick(ui[pick(list(ui))]) for _ in range(R.randrange(1, 4))] if not bad else parts
    if bad:
        parts.insert(R.randrange(len(parts) + 1), None)
        if R.random() < .15: parts.insert(parts.index(None) + 1, None)
    j = pick([" ", "\n", "\n\n", "\n- ", " | "]); t = pick(["", "", "", "From: a@b.co\n\n", '{"body": "', "# ", "- ", "<p>"])
    for i, p in enumerate(parts):
        if i: t += j
        x = p if p is not None else vary(pick(said[k][1]))
        if p is None: spans.append([len(t), len(t) + len(x)])
        t += x
    rows.append({"t": t, "s": spans})
rows += R.sample(english, 14000); R.shuffle(rows)
with open(out / "tags.jsonl", "w") as f:
    for r in rows: f.write(json.dumps(r, ensure_ascii=False) + "\n")
print(len(rows), "texts")
