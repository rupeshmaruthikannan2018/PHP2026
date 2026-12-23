"""Takes a login out of the student's request before anything else sees it.

People paste requests such as "Log in (roll number 21CS1185, password abc). Register me…".
The login is kept in memory for this run only and used by the driver to sign in. The model,
the logs and the panel get the request without it.
"""

from __future__ import annotations

import re

_LINK = r"\s*(?:\b(?:is|as)\b\s*|[:=]\s*)?"
_VALUE = r"(?:\"(?P<q>[^\"]+)\"|'(?P<s>[^']+)'|(?P<v>[^\s,;]+))"
_PASSWORD = re.compile(rf"(?i)\b(?:password|passcode|passphrase|pwd)\b(?P<link>{_LINK}){_VALUE}")
_USER = re.compile(
    rf"(?i)\b(?:roll\s*(?:number|no\.?|id)?|reg(?:istration|ister)?\s*(?:number|no\.?|id)|student\s*(?:number|no\.?|id)"
    rf"|user\s*-?\s*(?:name|id)|login\s*(?:name|id)|e-?mail(?:\s*(?:address|id))?)(?P<link>{_LINK}){_VALUE}"
)


def _value(m: re.Match) -> tuple[str, int, int]:
    """(value, start, end) without punctuation that belongs to the sentence."""
    group = next(g for g in ("q", "s", "v") if m[g])
    text = m[group]
    if group == "v":
        text = text.rstrip(".")
        if text.endswith(")") and text.count(")") > text.count("("):
            text = text[:-1]
    return text, m.start(group), m.start(group) + len(text)


def take_login(request: str) -> tuple[str, tuple[str, str] | None]:
    """(request without the login, (user name, password) or None)."""
    user = next((m for m in _USER.finditer(request) if re.search(r"\d|@", _value(m)[0]) or m["link"].strip()), None)
    secret = next((m for m in _PASSWORD.finditer(request) if user or m["link"].strip()), None)
    if secret is None:
        return request, None
    password, *_ = _value(secret)
    name = _value(user)[0] if user else ""
    clean = request
    # From the back, so that earlier positions stay right.
    cuts = [(*_value(secret)[1:], "[kept private]")] + ([(*_value(user)[1:], "[kept private]")] if user else [])
    for start, end, shown in sorted(cuts, reverse=True):
        clean = clean[:start] + shown + clean[end:]
    clean = clean.replace(password, "[kept private]") if len(password) >= 4 else clean
    return clean, (name, password) if name else None
