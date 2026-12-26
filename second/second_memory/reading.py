"""Read who, what and the value from a note, in any wording: a judgement about each word, not a list of phrases.

The small language model already gives every word a meaning in its sentence. A small network learned from
``bench/reading.txt`` tells which words are a name, a home, a job, a figure and so on. What the owner taught by
marking a value counts on top, and is worked out again from the notes that exist, so erasing a note erases it too.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from .text import content_tokens

TAGS = ("none", "name", "home", "job", "employer", "age", "label", "figure", "who", "gone")
SLOTS = ("name", "home", "job", "employer", "age")
INNER = 48  # the size of the layer between the features and the tags
LOOKS, SCALE = 0.05, 10  # so that the numbers of the features are about as large as a network learns well from
NETS = 3  # networks that learned from the same lines and vote, because one alone is moody about rare wordings
_SOMEBODY = {"he", "she", "they", "his", "her", "their", "him", "them",
             "woh", "wo", "avan", "avar", "aval", "वह", "वो", "அவன்", "அவர்", "அவள்"}
_EDGE = "\"'“”‘’()[]{}<>.,;:!?।…-–—"


class WordEmbedder(Protocol):
    def words(self, texts: list[str]) -> list[Any]: ...


@dataclass(frozen=True)
class Reading:
    """One thing a note states."""

    who: str  # "user" or the word for the person, such as "wife"
    what: str
    value: str
    sure: float
    ended: bool = False


@dataclass(frozen=True)
class Shown:
    """What the owner showed about one sentence: this value is that. Without ``what`` there is nothing to keep in it."""

    sentence: str
    who: str
    what: str
    value: str


def split(text: str) -> list[str]:
    return text.split()


def features(words: Sequence[str], seen: Any) -> Any:
    """For each word: its own vector, those beside it, that of the sentence, and what it looks like."""
    import numpy as np

    h = np.asarray(seen, np.float32)
    h = h / np.maximum(np.linalg.norm(h, axis=1, keepdims=True), 1e-9)
    nothing = np.zeros((1, h.shape[1]), np.float32)
    bare = [w.strip(_EDGE) for w in words]
    looks = np.array([[any(c.isdigit() for c in w), b != "" and all(c.isdigit() or c in ".,/%" for c in b), w[:1].isupper(),
                       n == 0, n == len(words) - 1, w[-1:] in ",.;:!?।"]
                      for n, (w, b) in enumerate(zip(words, bare, strict=True))], np.float32)
    return np.concatenate([h, np.concatenate([nothing, h[:-1]]), np.concatenate([h[1:], nothing]),
                           np.repeat(h.mean(0, keepdims=True), len(h), 0), looks * LOOKS], axis=1) * SCALE


def unpack(raw: bytes) -> tuple[Any, list[tuple[Any, ...]]]:
    """What is subtracted from the features first, and the numbers of each network."""
    import numpy as np

    t = np.frombuffer(raw, np.float16).astype(np.float32)
    wide = (len(t) - NETS * (INNER + (INNER + 1) * len(TAGS))) // (NETS * INNER + 1)
    nets = []
    for part in np.split(t[wide:], NETS):
        w1, b1, w2, b2 = np.split(part, np.cumsum([wide * INNER, INNER, INNER * len(TAGS)]))
        nets.append((w1.reshape(wide, INNER), b1, w2.reshape(INNER, -1), b2))
    return t[:wide], nets


@lru_cache(maxsize=1)
def _weights() -> tuple[Any, list[tuple[Any, ...]]]:
    return unpack((Path(__file__).parent / "reading.f16").read_bytes())


def shares(x: Any) -> Any:
    """How surely each word has each tag."""
    import numpy as np

    middle, nets = _weights()
    votes = []
    for w1, b1, w2, b2 in nets:
        s = np.tanh((x - middle) @ w1 + b1) @ w2 + b2
        e = np.exp(s - s.max(1, keepdims=True))
        votes.append(e / e.sum(1, keepdims=True))
    return sum(votes) / len(votes)


def facts(words: Sequence[str], p: Any) -> list[Reading]:
    """Join neighbouring words with the same tag, and pair each value with its label and its person."""
    best = p.argmax(1)
    values = [TAGS.index(t) for t in SLOTS]
    for n in range(1, len(words)):  # "Green" as an employer and "Park" as a home are one place
        a, b = best[n - 1], best[n]
        if a != b and a in values and b in values and words[n - 1][-1:] not in ",;:!?":
            best[n - 1 : n + 1] = a if p[n - 1, a] + p[n, a] >= p[n - 1, b] + p[n, b] else b
    spans: list[tuple[str, str, float, int]] = []
    n = 0
    while n < len(words):
        end = n + 1
        while end < len(words) and best[end] == best[n] and words[end - 1][-1:] not in ",;:!?":
            end += 1
        if best[n]:
            text = " ".join(words[n:end]).strip(_EDGE + " ")
            if text:
                spans.append((TAGS[best[n]], text, float(p[range(n, end), best[n]].mean()), n))
        n = end
    who = [s for s in spans if s[0] == "who"]
    labels = [s for s in spans if s[0] == "label"]
    out = []
    for tag, text, sure, at in spans:
        # "My wife lives in Pune", but "living in Pune with my wife". Only a name can come first: "Asha is my wife".
        near = [w for w in who if w[3] < at] or (who if tag == "name" else [])
        person = min(near, key=lambda s: abs(s[3] - at)) if near else None
        owner = re.sub(r"['’]?s$", "", person[1].lower()) if person and tag != "gone" else "user"
        if owner in _SOMEBODY:
            continue
        if tag in SLOTS:
            out.append(Reading(owner, tag, text, sure))
        elif tag == "figure" and labels:
            label = min(labels, key=lambda s: abs(s[3] - at))
            out.append(Reading(owner, label[1].lower(), text, min(sure, label[2])))
        elif tag == "gone":
            out.append(Reading("user", text.lower(), "", sure, ended=True))
    return out


LIKE, SAME = 0.55, 0.7  # how alike two wordings must be to carry a value over, and to say that both hold nothing


def meant_as(words: Sequence[str], seen: Any) -> Any:
    """The meaning of each word in its sentence, without what all words share."""
    import numpy as np

    h = np.asarray(seen, np.float32)
    h = h / np.maximum(np.linalg.norm(h, axis=1, keepdims=True), 1e-9) - _weights()[0][: h.shape[1]] / SCALE
    return h / np.maximum(np.linalg.norm(h, axis=1, keepdims=True), 1e-9)


def place_of(words: Sequence[str], value: str) -> tuple[int, int]:
    """Where a value stands in a sentence, counted in words."""
    wanted = [w.strip(_EDGE).lower() for w in value.split()]
    bare = [re.sub(r"['’]s$", "", w.strip(_EDGE).lower()) for w in words]
    for n in range(len(words) - len(wanted) + 1):
        if bare[n : n + len(wanted)] == wanted:
            return n, n + len(wanted)
    return 0, 0


def carried(shown: Shown, told: Any, words: Sequence[str], seen: Any) -> tuple[float, str]:
    """How alike a sentence is to one the owner explained, and the words that stand where the value stood."""
    import numpy as np

    start, end = place_of(split(shown.sentence), shown.value)
    alike = told @ seen.T
    if not shown.what:
        return float(min(alike.max(1).mean(), alike.max(0).mean())), ""
    inside = np.zeros(len(told), bool)
    inside[start:end] = True
    if inside.all() or not inside.any():
        return 0.0, ""
    as_value, as_rest = alike[inside].max(0), alike[~inside].max(0)
    lead = as_value - as_rest
    marked = lead > 0
    weak = not marked.any()  # no word resembles the value more than the words around it
    if weak:
        marked = (lead == lead.max()) & (as_rest < 0.65)
    best = (0.0, 0, 0)
    n = 0
    while n < len(words):
        stop = n
        while stop < len(words) and marked[stop]:
            stop += 1
        if stop > n:
            best = max(best, (float(lead[n:stop].max()) + 1, n, stop))
        n = max(stop, n + 1)
    rest = np.ones(len(words), bool)
    rest[best[1] : best[2]] = False
    if best[0] == 0 or not rest.any():
        return 0.0, ""
    around = alike[~inside][:, rest]
    value = " ".join(words[best[1] : best[2]]).strip(_EDGE + " ")
    if not content_tokens(value) or value.lower() in ("now", "today"):
        return 0.0, ""
    return float(min(around.max(1).mean(), around.max(0).mean())) - 0.1 * weak, value
