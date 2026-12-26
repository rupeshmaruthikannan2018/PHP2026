"""Small, deterministic text tools. No model, no third-party package."""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from pathlib import Path

STOP = frozenset(
    """a an the and or but if then of to in on at for from by with about into over after before
    is are was were be been being am do does did done has have had having will would can could should
    may might must shall i me my mine we us our ours you your yours he him his she her hers it its they
    them their theirs this that these those there here what which who whom whose when where why how
    not no nor so than too very just also as s t d ll m re ve don didn doesn isn aren wasn weren won
    wouldn couldn shouldn hasn haven hadn now up out any some all more most other such only own same
    நான் நாங்கள் என் எனது எனக்கு என்ன எங்கே எங்கு எப்போது யார் எது मैं हम मेरा मेरी मेरे मुझे
    enga enna eppo yaar kahan kya kab kaun hai hoon क्या कहाँ कहां कब कौन है हूँ हूं हैं में का की के को
    """.split()
)

ANTONYMS = [
    ("love", "hate"), ("like", "dislike"), ("enable", "disable"), ("allow", "forbid"),
    ("allow", "deny"), ("open", "close"), ("start", "stop"), ("accept", "reject"),
    ("increase", "decrease"), ("active", "inactive"), ("on", "off"), ("true", "false"),
    ("public", "private"), ("married", "divorced"), ("married", "single"), ("vegetarian", "meat"),
    ("vegan", "meat"), ("morning", "evening"), ("hot", "cold"), ("approve", "revoke"),
    ("approved", "revoked"), ("safe", "unsafe"), ("light", "dark"), ("buy", "sell"),
    ("keep", "remove"), ("early", "late"), ("before", "after"), ("optional", "required"),
]
NEGATIONS = frozenset(
    "not no illa illai nahi nahin never none cannot without stopped quit longer anymore dont doesnt didnt isnt arent "
    "wasnt werent wont cant shouldnt wouldnt couldnt hasnt havent hadnt "
    # Hindi, Tamil, Telugu, Bengali, Spanish, French, German
    "नहीं नही मत இல்லை அல்ல வேண்டாம் లేదు కాదు না নয় "
    "nunca jamás ningún nadie jamais aucun nicht kein keine nie".split()
)
HEDGES = re.compile(
    r"\b(maybe|perhaps|might|probably|possibly|considering|thinking (?:of|about)|if i|would like to|"
    r"hope to|wish|dream(?:ing)? of|not sure|pretend|imagine|could be|used to|quizás|tal vez|peut-être|vielleicht)\b|"
    r"शायद|ஒருவேளை|బహుశా|হয়তো",
    re.I,
)
_ZERO_WIDTH = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\u00ad\ufeff]")
# \w leaves out the vowel signs of Indic, Thai and Arabic scripts, so those blocks are added.
_CHAR = r"[\w\u0300-\u036f\u0610-\u065f\u0900-\u0963\u0966-\u0dff\u0e00-\u0e7f]"
_WORD = re.compile(rf"{_CHAR}+(?:[.\-:/@]{_CHAR}+)*")


def normalise(text: str) -> str:
    """Settle on one form of the text: standard Unicode, no invisible characters, single spaces."""
    text = unicodedata.normalize("NFKC", text)
    text = _ZERO_WIDTH.sub("", text).replace("\u2019", "'").replace("\u2018", "'")
    return re.sub(r"\s+", " ", text).strip()


@lru_cache(maxsize=50_000)
def stem(word: str) -> str:
    """A light suffix stripper. It only has to map both sides the same way."""
    if len(word) <= 3 or any(c.isdigit() for c in word):
        return word
    for suffix, repl in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("edly", ""), ("ed", ""),
                         ("es", ""), ("s", "")):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            if suffix == "s" and word.endswith(("ss", "us", "is")):
                continue
            word = word[: len(word) - len(suffix)] + repl
            if suffix in ("ing", "ed") and len(word) > 3 and word[-1] == word[-2] != "l":
                word = word[:-1]
            break
    return word[:-1] if len(word) > 4 and word.endswith("e") else word


_FORMS = {form: group for group in (g.split("/") for g in """be/been buy/bought bring/brought build/built catch/caught
    choose/chose/chosen come/came do/did/done draw/drew/drawn drink/drank/drunk drive/drove/driven eat/ate/eaten
    fall/fell/fallen feel/felt fight/fought find/found fly/flew/flown forget/forgot/forgotten get/got/gotten give/gave/given
    go/went/gone grow/grew/grown hear/heard hold/held keep/kept know/knew/known leave/left lend/lent lose/lost make/made
    mean/meant meet/met pay/paid ride/rode/ridden run/ran say/said see/saw/seen sell/sold send/sent sing/sang/sung sit/sat
    sleep/slept speak/spoke/spoken spend/spent stand/stood steal/stole/stolen swim/swam/swum take/took/taken teach/taught
    tell/told think/thought throw/threw/thrown wake/woke/woken wear/wore/worn win/won write/wrote/written child/children
    person/people wife/wives""".split()) for form in group}


def with_forms(terms: list[str]) -> list[str]:
    """Add the irregular forms of each word: a search for "buy" must also find "bought"."""
    return list(dict.fromkeys(f for t in terms for f in (t, *_FORMS.get(t, ()))))


def words(text: str) -> list[str]:
    return _WORD.findall(normalise(text).lower().replace("'", ""))


def content_tokens(text: str) -> set[str]:
    return {stem(w) for w in words(text) if w not in STOP and w not in NEGATIONS}


@lru_cache(maxsize=1)
def _everyday() -> dict[str, tuple[str, ...]]:
    """For each word in everyday.txt, the words for the same idea in the other languages."""
    same: dict[str, tuple[str, ...]] = {}
    for line in (Path(__file__).parent / "everyday.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith("#"):
            continue
        line_words = normalise(line).lower().split()
        first = next((n for n, w in enumerate(line_words) if not w.isascii()), len(line_words))
        english, others = tuple(line_words[:first]), tuple(line_words[first:])
        same |= {w: others for w in english if w not in same}  # "wage" is not looked up for "salary": both are English
        same |= {w: (*english, *(o for o in others if o != w)) for w in others if w not in same}
    return same


@lru_cache(maxsize=20_000)
def same_meaning(word: str) -> tuple[str, ...]:
    """The words for the same everyday idea in the other languages: "kiraya" for "rent"."""
    known = _everyday()
    if word in known or word.isascii():
        return known.get(word, ())
    # Tamil and Hindi join endings to the word.
    longest = max((k for k in known if not k.isascii() and len(k) > 3 and word.startswith(k.removesuffix("ம்").rstrip("்ா"))),
                  key=len, default="")
    return known.get(longest, ())


def meaning_tokens(text: str) -> set[str]:
    """The telling words of a text, and what they are in the other languages."""
    return content_tokens(text) | {stem(o) for w in words(text) for o in same_meaning(w)}


def glossed(text: str) -> str:
    """Tamil or Hindi in English letters, with the known words in English: "maathirai kaalai la" is "tablet morning la".

    The language model has read little text of that kind, and understands the mix far better.
    """
    if not romanised(text):
        return text
    others = [(w, same_meaning(w.lower())) for w in re.findall(r"\w+|\W+", text)]
    return "".join(o[0] if o and o[0].isascii() else w for w, o in others)


def romanised(text: str) -> bool:
    """Tamil or Hindi typed in English letters, as far as the small words of English can tell."""
    return text.isascii() and not _SMALL_ENGLISH.search(text)


_SMALL_ENGLISH = re.compile(r"\b(?:the|my|i|i'm|we|is|are|a|an|to|at|in|of|and|was|for|with|on|have|had|she|he|it|do)\b",
                            re.I)


def containment(a: set[str], b: set[str]) -> float:
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a or b else 1.0


_NUMBER = re.compile(r"(?<![\w.])[$€£₹]?\d[\d,]*(?:\.\d+)?%?(?![\w])")
_ANCHORS = [
    re.compile(r"https?://\S+", re.I),
    re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
    re.compile(r"\b\d{1,2}:\d{2}\b"),
    re.compile(r"\bv?\d+(?:\.\d+)+\b"),
    re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"),
    re.compile(r"\b(?=[A-Za-z0-9-]*\d)(?=[A-Za-z0-9-]*[A-Za-z])[A-Za-z0-9-]{4,}\b"),
]


def quantities(text: str) -> set[str]:
    return {m.replace(",", "").strip("$€£₹") for m in _NUMBER.findall(normalise(text))}


def anchors(text: str) -> set[str]:
    """Values that must be copied exactly: numbers, dates, links, addresses, versions, ids."""
    text = normalise(text)
    found = quantities(text)
    for pattern in _ANCHORS:
        found |= {m.rstrip(".,;)").lower() for m in pattern.findall(text)}
    return found


def negated(text: str) -> bool:
    return bool(NEGATIONS & set(words(text)))


def opposed(a: str, b: str) -> str | None:
    """Say why two texts about the same thing cannot both be current, or return None."""
    wa, wb = {stem(w) for w in words(a)}, {stem(w) for w in words(b)}
    for x, y in ANTONYMS:
        x, y = stem(x), stem(y)
        if (x in wa and y in wb and y not in wa and x not in wb) or (
            y in wa and x in wb and x not in wa and y not in wb
        ):
            return f"opposite words ({x} / {y})"
    qa, qb = quantities(a), quantities(b)
    if qa and qb and not qa & qb:
        return "different values (" + ", ".join(sorted(qa)) + " / " + ", ".join(sorted(qb)) + ")"
    if negated(a) != negated(b):
        return "one denies the other"
    return None


def sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.!?\u0964\u0965])\s+|\n+", text.strip())
    return [p.strip() for p in parts if p.strip()]


_PART = re.compile(  # where one sentence says two things: "I live in Pune now, so ...", "... since I work nights"
    r"[,;:()\u2014\u2013] *(?:(?:and|but|so|since|because|as|while|which|then|also|though)\b,? )*"
    r"| (?=(?:and|but|so|since|because|while|given that|especially with|now that) (?:I|my|we|our|I['\u2019]m)\b)", re.I)
_OWN = re.compile(r"\b(?:I|me|my|we|us|our|I['\u2019]\w+)\b", re.I)


def own_parts(sentence: str) -> list[str]:
    """The parts of a sentence in which someone speaks of themselves, or the sentence itself if no part does."""
    parts = [p.strip() for p in _PART.split(sentence)]
    return list(dict.fromkeys(p for p in parts if len(p.split()) >= 3 and _OWN.search(p))) or [sentence]


def estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


_RELATIVES = {word: names[0] for names in (
    ("mother", "mom", "mum", "mummy", "amma", "maa", "அம்மா", "माँ", "मां"),
    ("father", "dad", "daddy", "appa", "papa", "அப்பா", "पापा", "पिता"),
    ("wife", "manaivi", "pondatti", "மனைவி", "பொண்டாட்டி", "बीवी", "पत्नी", "biwi", "patni", "begum", "बेगम"),
    ("husband", "purushan", "கணவர்", "पति", "pati", "shauhar", "शौहर"),
    ("daughter", "magal", "ponnu", "மகள்", "பொண்ணு", "बेटी", "beti"),
    ("son", "magan", "paiyan", "payyan", "மகன்", "பையன்", "बेटा", "beta"),
    ("sister", "sis", "akka", "thangachi", "thangai", "அக்கா", "தங்கை", "बहन", "behen"),
    ("brother", "anna", "thambi", "அண்ணன்", "தம்பி", "भाई", "bhai"),
    ("friend", "nanban", "thozhi", "நண்பன்", "நண்பர்", "தோழி", "dost", "saheli", "दोस्त", "सहेली"),
    ("girlfriend", "gf"), ("boyfriend", "bf"),
    ("grandson", "peran", "பேரன்", "पोता", "pota"), ("granddaughter", "pethi", "பேத்தி", "पोती", "poti"),
    ("grandmother", "grandma", "gran", "nan", "granny", "paati", "பாட்டி", "दादी", "नानी", "dadi", "nani"),
    ("grandfather", "grandpa", "grandad", "granddad", "thatha", "தாத்தா", "दादा", "नाना", "dada", "nana"),
    ("partner",), ("fiance", "fiancee", "fiancé", "fiancée", "mangetar", "मंगेतर"),
    ("nephew",), ("niece",), ("cousin",)) for word in names}


def _owner(word: str) -> str:
    """ "mother" for "mother's", and for "mothers" as it is often typed."""
    if word in _RELATIVES:
        return word
    if word.isascii():
        return re.sub(r"['\u2019]?s$", "", word)
    # Tamil and Hindi join endings to the word: "மகளுக்கு" is "to the daughter". A closing dot or vowel sign gives way.
    return next((r for r in _RELATIVES if not r.isascii() and len(r) > 3 and word.startswith(r.rstrip("்ा"))), word)


def relative(word: str) -> str:
    """One word for one relation, so "what is my father's name" finds "en appa peru Selvam"."""
    return _RELATIVES.get(_owner(word), word)


def is_relative(word: str) -> bool:
    return _owner(word) in _RELATIVES


def same_relatives(word: str) -> list[str]:
    """Every known word for the relation that ``word`` names, or nothing."""
    first = relative(word) if is_relative(word) else ""
    return [w for w, r in _RELATIVES.items() if r == first]
