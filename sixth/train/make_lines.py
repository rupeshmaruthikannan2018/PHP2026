"""Draws lines of text for train_sight.py, the model that reads text in pictures.

Fonts come from this computer. The texts are comment lines of the Go source
tree, made-up mail and web addresses, amounts and random letters. No test text
of this project is used.

    python train/make_lines.py GO_SOURCE_FOLDER OUT.npz COUNT SEED [FONT ...]

More fonts, for example the woff files of @fontsource packages, are used for
half of the lines. The packages roboto, open-sans, lora, source-code-pro,
merriweather and nunito were kept out for the test (tests/pictures.js).
"""
import glob, io, random, string, subprocess, sys
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

H = 24
CHARS = "".join(chr(c) for c in range(32, 127))
SKIP = ("emoji", "symbol", "unifont", "wenquan", "ipa", "loma", "opens", "csur")


def fonts():
    out = subprocess.run(["fc-list", ":lang=en", "file"], capture_output=True, text=True).stdout
    fs = [l.strip().rstrip(":").strip() for l in out.splitlines()]
    return sorted(f for f in fs if f.lower().endswith((".ttf", ".otf", ".ttc")) and not any(s in f.lower() for s in SKIP))


def prose(root):
    out = []
    for f in sorted(glob.glob(root + "/**/*.go", recursive=True))[:4000]:
        if "testdata" in f: continue
        for l in open(f, errors="ignore"):
            l = l.strip()
            if l.startswith("// ") and 12 < len(l) < 110 and l.isascii():
                out.append(l[3:].strip())
    return out


def made_up(r, words):
    w = lambda: r.choice(words).lower()
    k = r.random()
    if k < .2:
        return f"{w()}.{w()}@{w()}-{w()}.{r.choice(['com', 'net', 'org', 'io', 'example', 'co.in'])}"
    if k < .35:
        return f"https://{w()}.{w()}.{r.choice(['com', 'dev', 'org'])}/{w()}/{r.randint(1, 9999)}?{w()}={w()}"
    if k < .5:
        return f"{r.choice(['$', 'Rs. ', 'EUR ', ''])}{r.randint(1, 99999):,}.{r.randint(0, 99):02d} {w()} {r.randint(1, 31)}/{r.randint(1, 12)}/{r.randint(1990, 2030)}"
    if k < .65:
        return "".join(r.choice(string.ascii_letters + string.digits + "_-") for _ in range(r.randint(6, 30)))
    if k < .8:
        return " ".join(w().upper() if r.random() < .7 else w().title() for _ in range(r.randint(1, 6)))
    if k < .9:
        return "".join(r.choice(CHARS) for _ in range(r.randint(4, 24))).strip() or "x"
    return " ".join(w() for _ in range(r.randint(1, 8))) + r.choice(["", ".", "!", "?", ":", ";"])


def draw(r, text, font):
    """Returns the inked part of the line, dark on light, H high."""
    l, t, x, b = font.getbbox(text)
    if x - l < 3 or b - t < 3:
        return None
    pad = 6
    bg, fg = r.randint(0, 255), r.randint(0, 255)
    while abs(bg - fg) < 60:
        bg, fg = r.randint(0, 255), r.randint(0, 255)
    if r.random() < .5:
        bg, fg = (r.randint(225, 255), r.randint(0, 90)) if r.random() < .75 else (r.randint(0, 50), r.randint(170, 255))
    im = Image.new("L", (x - l + 2 * pad, b - t + 2 * pad), bg)
    ImageDraw.Draw(im).text((pad - l, pad - t), text, font=font, fill=fg)
    if r.random() < .15:
        im = im.rotate(r.uniform(-1.2, 1.2), Image.BILINEAR, fillcolor=bg)
    if r.random() < .25:
        im = im.filter(ImageFilter.GaussianBlur(r.uniform(.2, .035 * (b - t) + .25)))
    if r.random() < .25:
        f = io.BytesIO(); im.save(f, "JPEG", quality=r.randint(35, 90)); im = Image.open(f)
    a = np.asarray(im, np.float32)
    if r.random() < .25:
        a = a + np.random.default_rng(r.getrandbits(32)).normal(0, r.uniform(1, 10), a.shape)
    d = np.abs(a - bg) > .35 * abs(fg - bg)
    rows, cols = np.where(d.any(1))[0], np.where(d.any(0))[0]
    if len(rows) < 3 or len(cols) < 3:
        return None
    j = lambda: r.randint(0, 1)
    a = a[max(0, rows[0] - j()):rows[-1] + 1 + j(), max(0, cols[0] - j()):cols[-1] + 1 + j()]
    a = (a - bg) / (fg - bg)
    im = Image.fromarray(np.uint8(np.clip(a, 0, 1) * 255))
    w = max(4, round(im.width * H / im.height))
    return np.asarray(im.resize((w, H), Image.BILINEAR if im.height > H else Image.BICUBIC))


def main():
    root, out, n, seed = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
    r = random.Random(seed)
    lines = prose(root)
    words = sorted({w for l in lines for w in l.split() if w.isalpha() and len(w) > 1})
    fs, more, cache = fonts(), sys.argv[5:], {}
    pics, texts = [], []
    while len(pics) < n:
        t = r.choice(lines) if r.random() < .7 else made_up(r, words)
        if r.random() < .5 and " " in t:  # lines start and end anywhere
            w = t.split(); a = r.randrange(len(w)); t = " ".join(w[a:a + r.randint(1, 12)])
        if r.random() < .06:
            t = t.upper()
        k = (r.choice(more if more and r.random() < .5 else fs), int(10 + 38 * r.random() ** 2))
        if k not in cache:
            try: cache[k] = ImageFont.truetype(*k)
            except OSError: continue
        p = draw(r, t, cache[k])
        if p is not None and p.shape[1] <= 1400:
            pics.append(p); texts.append(t)
    np.savez_compressed(out, pics=np.concatenate([p.T for p in pics]), widths=np.array([p.shape[1] for p in pics]), texts=np.array(texts))


if __name__ == "__main__":
    main()
