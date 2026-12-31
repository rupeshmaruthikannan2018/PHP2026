"""Teach the reader in second_memory/reading.py which words are a name, a home, a figure and so on.

Each line of reading.txt is filled a few times from the lists below it. ``--check`` keeps every fifth line apart and scores
the reader on those, so on wordings it was not taught. Without it, everything is learned and reading.f16 is written.
"""

from __future__ import annotations

import argparse
import os
import random
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from second_memory import reading
from second_memory.dense import SmallModel
from second_memory.extract import LEAST, SURE
from second_memory.text import normalise

HERE = Path(__file__).parent
ALSO = {  # taught as
    "person": "who", "role": "who", "titled": "name",
    "what": "label", "exam": "label", "number": "label", "code": "label", "thing": "figure", "date": "figure"}

JOINED = 0.2  # the share of examples that get a second one behind them


def lines() -> tuple[list[str], list[str], dict[tuple[str, str], list[str]]]:
    part, found = "", defaultdict(list)
    lists = {}
    for raw in (HERE / "reading.txt").read_text(encoding="utf-8").splitlines():
        if raw.startswith("#") or not raw.strip():
            continue
        if raw.startswith("== "):
            part = raw[3:]
        elif part == "lists":
            head, _, words = raw.partition(":")
            slot, kind = head.split()
            lists[slot, kind] = [w.strip() for w in words.split("|")]
        else:
            found[part].append(raw)
    return found["facts"], found["none"], lists


def language(line: str) -> str:
    bare = re.sub(r"\{\w+\}|[<>{}=]", "", line)
    if re.search("[\u0b80-\u0bff]", bare):
        return "ta"
    if re.search("[\u0900-\u097f]", bare):
        return "hi"
    romanised = (r"\b(?:naan|en|enn?aku|ennoda|ippo|la|ku|"
                 r"mera|meri|mere|main|hai|hoon|hu|ho|mujhe|hum|ab|kal|maine|vandhan|aaya|ko|kitta|bech|kiya|diya|vithaachu|aayiduchu)\b")
    return "ro" if re.search(romanised, bare) else "en"


def fill(line: str, lists: dict, rng: random.Random, fact: bool) -> tuple[list[str], list[int]]:
    kind = language(line)
    words, tags = [], []
    joined = ""
    for piece in re.split(r"(\{=?[^}]+\}|<[^>]+>)", line):
        if piece.startswith("{="):  # this very word is the label
            text, tag = piece[2:-1], reading.TAGS.index("label") if fact else 0
        elif piece.startswith("{"):
            slot = piece[1:-1]
            asked = slot.removeprefix("old")
            choice = lists.get((asked, kind)) or lists.get((asked, "all")) or lists[asked, "en"]
            if kind == "ro" and asked in ("label", "who") and rng.random() < 0.3:
                choice = lists[asked, "en"]
            text = rng.choice(choice)
            untold = not fact and asked not in ("label", "who", "person", "role", "number", "code")
            tag = 0 if slot.startswith("old") or untold else reading.TAGS.index(ALSO.get(asked, asked))
        elif piece.startswith("<"):  # "he" is somebody too, only not one worth a name
            text, tag = piece[1:-1], reading.TAGS.index("who")
        else:
            text, tag = piece, 0
        if words and text and not text[0].isspace() and not joined.endswith(" "):  # "{who}'s" and "{home},"
            first, *rest = text.split() or [""]
            words[-1] += first
            words += rest
            tags += [tag] * len(rest)
        else:
            words += text.split()
            tags += [tag] * len(text.split())
        joined = text
    style = rng.random()
    if style < 0.4:
        words = [w.lower() for w in words]
    elif style < 0.5:
        words = [w[:1].upper() + w[1:] if n == 0 else w for n, w in enumerate(words)]
    if rng.random() < 0.15:
        words = [w.replace("'", "") for w in words]
    if rng.random() < 0.2:
        words[-1] += "."
    return words, tags


def examples(chosen: list[tuple[str, bool]], lists: dict, times: int, seed: int) -> list[tuple[list[str], list[int]]]:
    rng = random.Random(seed)
    made = [fill(line, lists, rng, fact) for line, fact in chosen for _ in range(times)]
    kinds = [language(line) for line, _ in chosen for _ in range(times)]
    for n in range(len(made)):  # people put two things in one note: "58 last week, still a driving instructor"
        m = rng.randrange(len(made))
        if rng.random() < JOINED and kinds[n] == kinds[m]:
            (first, tags), (second, more) = made[n], made[m]
            joint = [*first[:-1], first[-1].rstrip(".") + ","] if kinds[n] != "en" or rng.random() < 0.6 else [*first, "and"]
            made[n] = joint + second, tags + [0] * (len(joint) - len(first)) + more
    return made


def table(model: SmallModel, made: list) -> tuple[np.ndarray, np.ndarray]:
    seen = model.words([normalise(" ".join(w)) for w, _ in made])
    return (np.concatenate([reading.features(w, s) for (w, _), s in zip(made, seen, strict=True)]),
            np.concatenate([np.array(t) for _, t in made]))


def learn(x: np.ndarray, y: np.ndarray, rounds: int = 30, seed: int = 0) -> list[np.ndarray]:
    """A layer of a few numbers between the features and the tags, so that "lives in" counts differently after "she"."""
    rng = np.random.default_rng(seed)
    count = np.bincount(y, minlength=len(reading.TAGS))
    weight = (1 / np.sqrt(np.maximum(count, 1)))[y].astype(np.float32)
    weight /= weight.mean()
    w1 = rng.normal(0, 0.05, (x.shape[1], reading.INNER)).astype(np.float32)
    w2 = rng.normal(0, 0.1, (reading.INNER, len(reading.TAGS))).astype(np.float32)
    b1, b2 = np.zeros(reading.INNER, np.float32), np.zeros(len(reading.TAGS), np.float32)
    parts = [w1, b1, w2, b2]
    speed, size = [np.zeros_like(p) for p in parts], [np.zeros_like(p) for p in parts]
    step = 0
    for r in range(rounds):
        order = rng.permutation(len(x))
        rate = 3e-3 * (1 - r / rounds) + 1e-4
        for start in range(0, len(x), 256):
            n = order[start : start + 256]
            drop = (rng.random((len(n), x.shape[1])) > 0.5) / 0.5
            seen = (x[n] * drop).astype(np.float32)
            inner = np.tanh(seen @ w1 + b1)
            s = inner @ w2 + b2
            e = np.exp(s - s.max(1, keepdims=True))
            e /= e.sum(1, keepdims=True)
            e[np.arange(len(n)), y[n]] -= 1
            e *= weight[n, None] / len(n)
            back = (e @ w2.T) * (1 - inner**2)
            step += 1
            for k, slope in enumerate((seen.T @ back + 1e-4 * w1, back.sum(0), inner.T @ e + 1e-4 * w2, e.sum(0))):
                speed[k] = 0.9 * speed[k] + 0.1 * slope
                size[k] = 0.999 * size[k] + 0.001 * slope**2
                by = (speed[k] / (1 - 0.9**step)) / (np.sqrt(size[k] / (1 - 0.999**step)) + 1e-8)
                parts[k] -= (rate * by).astype(np.float32)
    return parts


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--check", action="store_true")
    p.add_argument("--times", type=int, default=12)
    a = p.parse_args()
    facts, none, lists = lines()
    every = [(x, True) for x in facts] + [(x, False) for x in none]
    random.Random(1).shuffle(every)
    apart = every[::5] if a.check else []
    model = SmallModel(os.environ["SECOND_MODEL"])
    x, y = table(model, examples([x for x in every if x not in apart], lists, a.times, 1))
    middle = x.mean(0)
    x -= middle
    with ThreadPoolExecutor(reading.NETS) as pool:
        nets = list(pool.map(lambda seed: learn(x, y, seed=seed), range(reading.NETS)))
    made = np.concatenate([middle, *(p.ravel() for net in nets for p in net)]).astype(np.float16).tobytes()
    if not a.check:
        (HERE.parent / "second_memory/reading.f16").write_bytes(made)
        return
    ready = reading.unpack(made)
    reading._weights = lambda: ready
    test = examples(apart, lists, 4, 2)
    right = clear = clear_right = unclear = unclear_right = 0
    for (words, tags), seen in zip(test, model.words([normalise(" ".join(w)) for w, _ in test]), strict=True):
        want = np.eye(len(reading.TAGS))[tags]
        read = reading.facts(words, reading.shares(reading.features(words, seen)))
        found = {(r.who, r.what, r.value) for r in read}
        should = {(r.who, r.what, r.value) for r in reading.facts(words, want)}
        right += found == should
        for r in read:
            ok = (r.who, r.what, r.value) in should
            if r.sure >= SURE:
                clear, clear_right = clear + 1, clear_right + ok
            elif r.sure >= LEAST:
                unclear, unclear_right = unclear + 1, unclear_right + ok
        if found != should:
            print(" ".join(words), "|", sorted(found - should), "| missed", sorted(should - found))
    print(f"{right}/{len(test)} sentences read exactly right")
    print(f"facts taken at once: {clear_right}/{clear} right; facts asked about: {unclear_right}/{unclear} right")


if __name__ == "__main__":
    main()
