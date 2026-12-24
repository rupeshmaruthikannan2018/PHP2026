"""More languages, one JSON file each in the `languages` folder.

    python -m consenttrace language te --out languages/te.json

writes the English text to translate. Every file is checked for missing lines when it is read.
"""

import json
import re
from pathlib import Path

from .demo_data import SCENARIOS
from .notice import TEXT
from .words import WORDS

FOLDER = Path(__file__).resolve().parents[1] / "languages"
PER_SCENARIO = ("purposeText", "fieldText", "useText")


class LanguageError(Exception):
    pass


def blank(code):
    english = next(iter(WORDS.values()))
    return {"code": code, "notice": TEXT["en"], "words": {k: k for k in english},
            "scenarios": {n: {t: s[t]["en"] for t in PER_SCENARIO} for n, s in SCENARIOS.items()}}


def _same(english, other, where):
    if isinstance(english, dict):
        if not isinstance(other, dict) or set(english) - set(other):
            missing = sorted(set(english) - set(other)) if isinstance(other, dict) else ["everything"]
            raise LanguageError(f"{where} is missing: {', '.join(missing)[:300]}")
        for key, text in english.items():
            _same(text, other[key], f"{where}, {key}")
    elif isinstance(english, list):
        if not isinstance(other, list) or not other or not all(isinstance(v, str) and v for v in other):
            raise LanguageError(f"{where} must be a list of texts")
    else:
        slots = r"\{\w+\}"
        if not isinstance(other, str) or not other.strip():
            raise LanguageError(f"{where} is empty")
        if set(re.findall(slots, english)) != set(re.findall(slots, other)):
            raise LanguageError(f"{where} must keep {' '.join(re.findall(slots, english)) or 'no slots'}")


def add(pack):
    """Check one language and make it available."""
    code = pack.get("code", "")
    if not re.fullmatch(r"[a-z]{2,3}", code) or code in ("en", "hi", "ta"):
        raise LanguageError("the code must be two or three letters, and not en, hi or ta")
    english = blank(code)
    _same(english["notice"], pack.get("notice"), "notice")
    _same(english["words"], pack.get("words"), "words")
    texts = pack.get("scenarios", {})
    for name in set(texts) & set(english["scenarios"]):
        _same(english["scenarios"][name], texts[name], name)
    for name in set(texts) & set(SCENARIOS):
        for kind in PER_SCENARIO:
            SCENARIOS[name][kind][code] = texts[name][kind]
    TEXT[code], WORDS[code] = pack["notice"], pack["words"]


def load_all(folder=FOLDER):
    for path in sorted(Path(folder).glob("*.json")):
        try:
            add(json.loads(path.read_text(encoding="utf-8-sig")))
        except (LanguageError, ValueError, AttributeError) as error:
            raise LanguageError(f"{path.name}: {error}") from error
