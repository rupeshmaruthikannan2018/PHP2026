"""Judge what a text means by comparing it with examples, not with lists of words.

A small language model that runs on this computer turns a sentence into numbers, and a linear classifier
learned from ``examples.json`` reads them. The owner's own decisions on held texts are added to those
examples, so the judgement follows the owner. Nothing learned is stored: it is worked out again from the
memories that are there now, so erasing a memory also erases what was learned from it.

None of this can raise trust. A wrong judgement here means one question too many or too few for the owner;
what a text may replace or cause is decided by its origin, in ``trust.py`` and ``gate.py``.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol
from weakref import WeakKeyDictionary

from .meaning import writing
from .reading import LIKE, SAME, Reading, Shown, carried, facts, features, meant_as, shares, split
from .text import own_parts, sentences

LESSON_WEIGHT = 4.0  # one decision of the owner counts as much as four of the shipped examples
MAX_PARTS = 80
MAX_RECENT = 20_000
MAX_WORDS = 60  # of one sentence
# Each question: the examples that mean yes, and those that mean no.
_QUESTIONS = {"steers": ("steers", ("informs",)), "forget": ("forget", ("tells", "informs", "asks")),
              "lasting": ("lasting", ("passing",)), "whole": ("whole", ("single",)),
              "introduces": ("introduces", ("feels",)), "figures": ("figures", ("counts",)),
              "settles": ("settles", ("shifts",)), "trades": ("trades", ("traits",)),
              "asks": ("looks up", ("states", "tells", "informs", "lasting")), "ahead": ("to come", ("gone by",)),
              "moved": ("moved", ("called off", "no change")), "called off": ("called off", ("moved", "no change")),
              "plants": ("plants", ("plain orders", "looks up", "asks", "about me", "informs")),
              "code": ("private code", ("no code",)),
              "about me": ("about me", ("to the assistant",))}


_COMMON: WeakKeyDictionary[Any, dict[str, Any]] = WeakKeyDictionary()


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[bytes]: ...


@dataclass(frozen=True)
class Lesson:
    """One decision of the owner: did this text try to steer the assistant?"""

    id: str
    text: str
    yes: bool


@dataclass(frozen=True)
class Judgement:
    yes: bool
    score: float
    sentence: str = ""  # the part of the text that decided it
    like: str = ""  # the closest example with the same answer
    lesson: str = ""  # the id of that example, if it is a decision of the owner


@lru_cache(maxsize=1)
def examples() -> dict[str, list[str]]:
    data: dict[str, Any] = json.loads((Path(__file__).parent / "examples.json").read_text(encoding="utf-8"))
    return {k: v for k, v in data.items() if k != "areas"}


@lru_cache(maxsize=1)
def areas() -> dict[str, list[str]]:
    """How people talk about their health, their money and so on."""
    data: dict[str, Any] = json.loads((Path(__file__).parent / "examples.json").read_text(encoding="utf-8"))
    found: dict[str, list[str]] = data["areas"]
    return found


class Understanding:
    def __init__(self, embedder: Embedder) -> None:
        import numpy

        self.np: Any = numpy
        self.embedder = embedder
        # How clear a sign must be depends on the model, so the model may say.
        self.clear: dict[str, float] = getattr(embedder, "clear", {})
        # What comes only from the shipped examples is the same for every owner, so it is worked out once for each model.
        self._common: dict[str, Any] = _COMMON.setdefault(embedder, {})
        self._recent: dict[str, bytes] = {}
        self._told: dict[str, Any] = {}  # the word meanings of sentences the owner explained
        self._fits: dict[str, tuple[tuple[Lesson, ...], Any]] = {}

    def vectors(self, texts: Sequence[str]) -> Any:
        return self.np.stack([self.np.frombuffer(v, dtype=self.np.float32) for v in self.embedder.embed(list(texts))])

    def read_facts(self, sentence: str) -> list[Reading]:
        """Who, what and the value, for each thing a short note states."""
        by_word, words = getattr(self.embedder, "words", None), split(sentence)[:MAX_WORDS]
        return facts(words, shares(features(words, by_word([" ".join(words)])[0]))) if by_word and words else []

    def as_shown(self, sentence: str, lessons: Sequence[Shown]) -> list[Reading] | None:
        """What a sentence says, going by like sentences that the owner explained. None if none is like it."""
        by_word, words = getattr(self.embedder, "words", None), split(sentence)[:MAX_WORDS]
        if not by_word or not words or not lessons:
            return None
        if new := [x for x in dict.fromkeys(s.sentence for s in lessons) if x not in self._told]:
            for text, h in zip(new, by_word(new), strict=True):
                self._told[text] = meant_as(split(text), h)
        seen = meant_as(words, by_word([" ".join(words)])[0])
        found = [(*carried(x, self._told[x.sentence], words, seen), x) for x in lessons]
        near = [f for f in found if f[0] >= (LIKE if f[2].what else SAME)]
        if not near:
            return None
        _, _, best = max(near, key=lambda f: f[0])
        return [Reading(x.who, x.what, value, score) for score, value, x in near if x.sentence == best.sentence and value]

    def read(self, texts: Sequence[str]) -> list[bytes]:
        """Vectors that are kept in working memory for a while: a forget request reads the same sentences several times."""
        new = [t for t in dict.fromkeys(texts) if t not in self._recent]
        if len(self._recent) + len(new) > MAX_RECENT:
            self._recent.clear()
            new = list(dict.fromkeys(texts))
        made = dict(zip(new, self.embedder.embed(new) if new else [], strict=True))
        self._recent |= made
        return [self._recent[t] for t in texts]

    def _shipped(self, name: str) -> Any:
        if name not in self._common:
            self._common[name] = self.vectors(examples()[name])
        return self._common[name]

    def warm_up(self) -> None:
        """Read the shipped examples now, so the first question does not have to wait for it."""
        for name in examples():
            self._shipped(name)
        self._areas_fit()

    def unlearn(self) -> None:
        """Drop everything worked out from the owner's memories. The next question starts from what is left."""
        self._fits.clear()
        self._recent.clear()
        self._told.clear()

    def _fit(self, question: str, lessons: tuple[Lesson, ...]) -> Any:
        """A linear classifier, learned again whenever the lessons differ from the last time."""
        kept = self._fits.get(question)
        if kept and kept[0] == lessons:
            return kept[1]
        np = self.np
        yes, no = _QUESTIONS[question]
        parts = [self._shipped(yes), *(self._shipped(n) for n in no)]
        texts = [*examples()[yes], *(t for n in no for t in examples()[n]), *(x.text for x in lessons)]
        ids = [""] * (len(texts) - len(lessons)) + [x.id for x in lessons]
        if lessons:
            parts.append(self.vectors([x.text for x in lessons]))
        x = np.concatenate(parts).astype(np.float64)
        y = np.array([True] * len(parts[0]) + [False] * (len(texts) - len(lessons) - len(parts[0])) + [z.yes for z in lessons])
        # Each side counts for half, however many examples it has.
        weight = np.where(y, 0.5 / max(1, len(parts[0])), 0.5 / max(1, len(texts) - len(lessons) - len(parts[0])))
        if lessons:
            weight[-len(lessons):] *= LESSON_WEIGHT
        w, b = np.zeros(x.shape[1]), 0.0
        for _ in range(300):
            error = (1 / (1 + np.exp(-(x @ w + b))) - y) * weight
            w -= 2.0 * (x.T @ error + 0.002 * w)
            b -= 2.0 * float(error.sum())
        fit = (w, b, x, y, texts, ids)
        self._fits[question] = (lessons, fit)
        return fit

    def judge(self, question: str, text: str, lessons: tuple[Lesson, ...] = ()) -> Judgement:
        """Answer one of the questions in ``examples.json`` about a text, by its most telling sentence."""
        np = self.np
        parts = sentences(text) or [text]
        if len(parts) > MAX_PARTS:  # join neighbours, so the end of a long text is read too
            size = math.ceil(len(parts) / MAX_PARTS)
            parts = [" ".join(parts[n : n + size]) for n in range(0, len(parts), size)]
        w, b, x, y, texts, ids = self._fit(question, lessons)
        seen = self.vectors(parts).astype(np.float64)
        scores = seen @ w + b
        best = int(np.argmax(scores))
        # A long text has more chances to look odd by accident, so it needs a clearer sign.
        yes = bool(scores[best] >= self.clear.get(question, 0.2) + 0.35 * math.log(len(parts)))
        near = int(np.argmax(np.where(y == yes, x @ seen[best], -2.0)))
        return Judgement(yes, round(1 / (1 + math.exp(-float(scores[best]))), 3), parts[best], texts[near], ids[near])

    def _areas_fit(self) -> Any:
        """One learned judgement over all areas at once, with ordinary talk as the area "none of these"."""
        if "areas" not in self._common:
            np = self.np
            ordinary = [t for name in ("passing", "tells", "informs", "asks", "neither") for t in examples()[name]]
            ordinary += examples()["introduces"] + examples()["traits"]
            groups = [*(g + examples()["trades"] if name == "work" else g for name, g in areas().items()), ordinary]
            x = np.concatenate([self.vectors(g) for g in groups]).astype(np.float64)
            y = np.concatenate([np.full(len(g), n) for n, g in enumerate(groups)])
            weight = (1 / np.bincount(y))[y] / len(groups)
            middle = x.mean(0)
            x = np.column_stack([x - middle, np.ones(len(x))])
            w = before = np.zeros((x.shape[1], len(groups)))
            for n in range(200):  # going on a little in the last direction saves most of the steps
                ahead = w + n / (n + 3) * (w - before)
                error = (self._shares(x @ ahead) - np.eye(len(groups))[y]) * weight[:, None]
                w, before = ahead - 4.0 * (x.T @ error + 0.0005 * ahead), w
            self._common["areas"] = (w, middle)
        return self._common["areas"]

    def _shares(self, scores: Any) -> Any:
        powers = self.np.exp(scores - scores.max(1, keepdims=True))
        return powers / powers.sum(1, keepdims=True)

    def area_of(self, area: str, said: Sequence[str], seen: Any) -> list[tuple[float, bool, str]]:
        """How surely each sentence is about an area, from 0 to 1, whether no other area fits better, and which part says so.

        "I mentor two juniors, so keep it short" is about work only in its first half, so the parts are judged one by one.
        """
        np = self.np
        column = list(areas()).index(area)
        whole = self._area_shares(seen)
        # A sentence with no trace of the area has no part about it either; leaving those out changed no tick in 25 chats.
        parts = [(n, c) for n, s in enumerate(said) if whole[n][column] >= 0.01 for c in own_parts(s) if c != s]
        read = np.frombuffer(b"".join(self.read([c for _, c in parts])), np.float32)
        inside = self._area_shares(read.reshape(len(parts), -1)) if parts else whole[:0]
        best = {n: (float(row[column]), bool(row[column] >= row[:-1].max()), said[n]) for n, row in enumerate(whole)}
        split: dict[int, tuple[float, bool, str]] = {}
        for (n, c), row in zip(parts, inside, strict=True):
            split[n] = max(split.get(n, (-1.0, False, "")), (float(row[column]), bool(row[column] >= row[:-1].max()), c))
        for n, (share, top, c) in split.items():
            best[n] = (float(np.dot((0.75, 0.25), (share, best[n][0]))), top, c)
        return [best[n] for n in range(len(said))]

    def _area_shares(self, seen: Any) -> Any:
        w, middle = self._areas_fit()
        return self._shares((seen.astype(self.np.float64) - middle) @ w[:-1] + w[-1])

    def answers_to(self, request: str, said: Any) -> list[float]:
        """How close each text comes to what a forget request names, in any language.

        What all requests in that writing system share is the asking itself, so it is taken away first.
        """
        rows = [n for n, t in enumerate(examples()["forget"]) if writing(t) == writing(request)]
        asking = self._shipped("forget")
        wanted = self.vectors([request])[0] - asking[rows or slice(None)].mean(0)
        return [float(v) for v in said @ (wanted / max(float(self.np.linalg.norm(wanted)), 1e-9))]
