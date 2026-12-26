"""PII redaction for Indian identifiers in free text. It fails closed.

Detectors only find what they know. So after masking, `residue` looks for anything that
still resembles an identifier, and the record is held back if it finds something.
"""

import re
import unicodedata

_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4]]
for _ in range(6):
    _P.append([_P[-1][_P[1][i]] for i in range(10)])


def verhoeff_ok(digits):
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def verhoeff_digit(digits):
    return next(str(d) for d in range(10) if verhoeff_ok(digits + str(d)))


def normalise(text):
    """Fold width and compatibility forms, native digits and invisible characters."""
    text = unicodedata.normalize("NFKC", text)
    out = []
    for ch in text:
        if unicodedata.category(ch) == "Cf":
            continue
        out.append(str(unicodedata.digit(ch)) if ch.isdigit() and not ch.isascii() else ch)
    return "".join(out)


_SEP = r"[\s.\-]?"
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
_NAME = r"[A-Z\u0900-\u0dff][\w\u0900-\u0dff.'’]*"
_KIN_NAMES = rf"(?:\[NAME\]|{_NAME})(?:\s+(?:\[NAME\]|{_NAME})){{0,3}}"
_NAMES = rf"{_NAME}(?:\s+{_NAME}){{0,3}}"

# Order matters: longer and more specific shapes come first.
PATTERNS = [
    ("EMAIL", re.compile(r"[\w.+\-]+\s?@\s?[\w\-]+(?:\.[\w\-]+)+")),
    ("UPI", re.compile(r"[\w.\-]{2,}@[a-z][a-z0-9]{1,}", re.I)),
    ("EMAIL", re.compile(r"[\w.+\-]+\s*[(\[]\s*at\s*[)\]]\s*[\w\-]+(?:\s*(?:\.|[(\[]\s*dot\s*[)\]])\s*[\w\-]+)*", re.I)),
    ("EMAIL", re.compile(r"[\w.+\-]+(?:\s+dot\s+[\w+\-]+)*\s+at\s+[\w\-]+(?:\s+dot\s+\w+)+", re.I)),
    ("GSTIN", re.compile(r"(?<![A-Za-z0-9])\d{2}[A-Z]{5}\d{4}[A-Z][A-Z0-9]Z[A-Z0-9](?![A-Za-z0-9])", re.I)),
    ("ABHA", re.compile(rf"(?<!\d)\d{{2}}{_SEP}\d{{4}}{_SEP}\d{{4}}{_SEP}\d{{4}}(?!\d)")),
    ("AADHAAR", re.compile(rf"(?<!\d)\d{{4}}{_SEP}\d{{4}}{_SEP}\d{{4}}(?!\d)")),
    ("AADHAAR", re.compile(r"(?<![A-Za-z0-9])[Xx*]{4}[\s\-]?[Xx*]{4}[\s\-]?\d{4}(?!\d)")),
    ("PHONE", re.compile(r"(?<![\w])(?:\+?91[\s\-]?|0)?\d{5}[\s\-]?\d{5}(?!\d)")),
    ("PHONE", re.compile(r"(?<![\w])(?:\+?91[\s\-]?|0)?\d{3}[\s\-]\d{3}[\s\-]\d{4}(?!\d)")),
    ("PHONE", re.compile(r"(?<![\w])0\d{2,4}[\s\-]\d{6,8}(?!\d)")),
    ("PAN", re.compile(r"(?<![A-Za-z0-9])[A-Z]{3}[ABCFGHJLPT][A-Z]\s?\d{4}\s?[A-Z](?![A-Za-z0-9])", re.I)),
    ("IFSC", re.compile(r"(?<![A-Za-z0-9])[A-Z]{4}0[A-Z0-9]{6}(?![A-Za-z0-9])", re.I)),
    ("VOTER_ID", re.compile(r"(?<![A-Za-z0-9])[A-Z]{3}\d{7}(?!\d)", re.I)),
    ("PASSPORT", re.compile(r"(?<![A-Za-z0-9])[A-Z]\s?\d{7}(?!\d)", re.I)),
    ("DRIVING_LICENCE", re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}[\s\-]?\d{2}[\s\-]?(?:19|20)\d{2}[\s\-]?\d{7}(?!\d)", re.I)),
    ("VEHICLE", re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}[\s\-]?\d{1,2}[\s\-]?[A-Z]{1,3}[\s\-]?\d{4}(?!\d)")),
    ("PARTIAL_ID", re.compile(r"(?i)\b(?:last|ending|ends)\s+(?:four|4|in|with)\s*(?:digits)?\s*(?P<v>\d{4})(?!\d)")),
    ("ACCOUNT", re.compile(r"(?<!\d)\d{9,18}(?!\d)")),
    ("DATE", re.compile(r"(?<![\d.])\d{1,2}[/\-.]\d{1,2}[/\-.](?:19|20)?\d{2}(?![\d])")),
    ("DATE", re.compile(r"(?<!\d)(?:19|20)\d{2}-\d{2}-\d{2}(?!\d)")),
    ("DATE", re.compile(rf"(?<!\d)\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH},?\s+(?:19|20)\d{{2}}", re.I)),
    ("DATE", re.compile(rf"\b{_MONTH}\s+\d{{1,2}},?\s+(?:19|20)\d{{2}}", re.I)),
    ("PINCODE", re.compile(r"(?<![\d.])[1-9]\d{2}\s?\d{3}(?![\d.]*\d)")),
    ("NAME", re.compile(
        rf"(?<!\w)(?i:mr|mrs|ms|dr|pt|shri|sri|smt|kumari|km|श्री|श्रीमती)\.?\s+(?P<v>{_NAMES})")),
    ("NAME", re.compile(
        rf"(?<![\w/])(?i:s/o|d/o|w/o|c/o|son of|daughter of|wife of|husband|father|mother|brother|"
        rf"sister|son|daughter|wife|nominee|guarantor|attendant)(?i:'s)?(?:\s+(?i:name))?\s*[:\-]?\s+(?P<v>{_KIN_NAMES})")),
    ("NAME", re.compile(
        rf"(?i:patient|customer|applicant|borrower|patient name|name|naam|नाम|मरीज़?|रोगी|நோயாளி|பெயர்)\s*(?i:is)?\s*[:\-]?\s+(?P<v>{_NAMES})")),
    ("ADDRESS", re.compile(
        r"(?i:address|residen(?:t of|ce)|resid(?:es|ing) at|lives (?:at|near|in)|h\.?\s?no|r/o)\s*[:\-]?\s*(?P<v>[^;\n]+?)(?=[;\n]|\.\s|\.?$)")),
]

_KEEP = re.compile(r"\[[A-Z_]+\]")


def _known_values(identity):
    """Values the provider already holds in structured fields, longest first."""
    values = []
    for field, value in identity.items():
        value = normalise(str(value)).strip()
        if len(value) >= 3:
            values.append((field.upper(), value))
        if field == "name":
            values += [("NAME", part) for part in value.split() if len(part) >= 3]
    return sorted(values, key=lambda v: -len(v[1]))


def redact(text, identity=None, own=()):
    """Return (masked text, {kind: count}). `own` are the project's extra {name, pattern} masks."""
    text = normalise(text)
    counts = {}

    def mask(kind):
        def replace(match):
            counts[kind] = counts.get(kind, 0) + 1
            if "v" in match.re.groupindex and match.group("v") is not None:
                start = match.start("v") - match.start()
                end = match.end("v") - match.start()
                whole = match.group()
                if _KEEP.fullmatch(match.group("v").strip()):
                    counts[kind] -= 1
                    return whole
                return whole[:start] + f"[{kind}]" + whole[end:]
            return f"[{kind}]"
        return replace

    for extra in own:
        text = re.sub(extra["pattern"], mask(extra["name"]), text)
    for kind, pattern in PATTERNS[:3]:  # before names, or "ravi@bank" loses only its "ravi"
        text = pattern.sub(mask(kind), text)
    for kind, value in _known_values(identity or {}):
        gaps = r"[\s.\-]*".join(re.escape(p) for p in re.split(r"[\s.\-]+", value) if p)
        text = re.sub(rf"(?<!\w){gaps}(?!\w)", mask(kind), text, flags=re.I)
    for kind, pattern in PATTERNS[3:]:
        text = pattern.sub(mask(kind), text)
    return text, {k: n for k, n in counts.items() if n}


_RESIDUE = [
    re.compile(r"\d(?:[\s.,\-/]{0,3}\d){6,}"),  # seven digits in a row, however they are spaced
    re.compile(r"@"),
    re.compile(r"(?i)\b(?:aadhaar|aadhar|pan|passport|a/c|account)\b(?:\s+(?:no|number|card))?\.?\s*[:\-]?\s*[a-z]{0,5}\d"),
    re.compile(r"(?i)\b(?:zero|one|two|three|four|five|six|seven|eight|nine|double)\b(?:[\s,\-]+(?:zero|one|two|three|four|five|six|seven|eight|nine|double)\b){4,}"),
]


def residue(text):
    """Leftovers that still look like an identifier after masking."""
    bare = _KEEP.sub(" ~ ", text)
    return [m.group() for pattern in _RESIDUE for m in pattern.finditer(bare)]
