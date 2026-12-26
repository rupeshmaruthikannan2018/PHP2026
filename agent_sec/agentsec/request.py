"""Takes a login out of the student's request before anything else sees it.

People paste requests such as "Log in (roll number 21CS1185, password abc). Register me…".
The login is kept in memory for this run only and used by the driver to sign in. The model,
the logs and the panel get the request without it.
"""

from __future__ import annotations

import re

_LINK = r"\s*(?:\b(?:is|as|ist|es|est|è|é|है|హే)(?!\w)\s*|[:=]\s*)?"
_VALUE = r"(?:\"(?P<q>[^\"]+)\"|'(?P<s>[^']+)'|(?P<v>[^\s,;]+))"
# A password must be found before any model is asked what the request means, so here its name in other languages is needed.
_SECRET = (
    "password|passcode|passphrase|pwd|passwort|kennwort|wachtwoord|lösenord|adgangskode|passord|salasana|mot de passe|contraseña|clave|senha|palavra-passe|parola|hasło|heslo|jelszó|şifre|пароль|лозинка"
    "|पासवर्ड|पासवर्ड|கடவுச்சொல்|பாஸ்வேர்ட்|పాస్‌వర్డ్|పాస్వర్డ్|ಪಾಸ್‌ವರ್ಡ್|പാസ്‌വേഡ്|പാസ്വേഡ്|পাসওয়ার্ড|পাসওয়ার্ড|પાસવર્ડ|ਪਾਸਵਰਡ|پاس ?ورڈ|كلمة المرور|كلمة السر|סיסמה|رمز عبور|รหัสผ่าน|mật khẩu|kata sandi|密码|密碼|パスワード|비밀번호"
)
_PASSWORD = re.compile(rf"(?i)(?<!\w)(?:{_SECRET})(?![^\W\d_])(?P<link>{_LINK}){_VALUE}")
_USER = re.compile(
    rf"(?i)\b(?:roll\s*(?:number|no\.?|id)?|reg(?:istration|ister)?\s*(?:number|no\.?|id)|student\s*(?:number|no\.?|id)"
    rf"|user\s*-?\s*(?:name|id)|login\s*(?:name|id)|e-?mail(?:\s*(?:address|id))?)(?P<link>{_LINK}){_VALUE}"
)


def is_secret(name: str) -> bool:
    """Does this name a password, a PIN or a card code?"""
    return bool(re.search(rf"(?i)(?<!\w)(?:{_SECRET}|pin|cvv|cvc|otp|card number|security code)(?![^\W\d_])(?!\s*code)", name))


def _value(m: re.Match) -> tuple[str, int, int]:
    """(value, start, end) without punctuation that belongs to the sentence."""
    group = next(g for g in ("q", "s", "v") if m[g])
    text = m[group]
    if group == "v":
        text = text.rstrip(".")
        if text.endswith(")") and text.count(")") > text.count("("):
            text = text[:-1]
    return text, m.start(group), m.start(group) + len(text)


SIGN_UP = re.compile(
    r"(?:please |can you |could you )?(?:(?:create|open|make|set ?up|register|get)\b(?!.*\b(?:to|into|in) (?:my |the )?(?:cart|bag|basket)\b).{0,40}?\b(?:accounts?|profile)\b(?!.{0,12}\b(?:page|settings)\b)"
    r"|sign (?:me )?up\b(?!.*\b(?:newsletter|updates|alerts)\b)|register(?: me| myself)?(?=\s*(?:$|[,.;:]|(?:on|at|to|in) (?:this|the|my)\b|here\b|(?:with|using|as)\b))"
    r"|fill (?:in |out |up )?(?:the |this )?(?:registration|sign[ -]?up|register))", re.I)
SIGN_IN = re.compile(r"(?:please |can you |could you )?(?:log ?in|sign ?in|log me in|sign me in|fill (?:in |out |up )?(?:the |this )?(?:log ?in|sign[ -]?in))\b", re.I)


# After "user name" or "password" these are ordinary words of the sentence, not the value.
_NOT_A_VALUE = re.compile(r"(?i)(?:and|or|to|for|in|on|at|of|from|with|then|the|my|your|a|an|is|are|was|fields?|box|page|form|link|button|settings?|manager|security|reset|change|again|here|there|below|above|please|if|when|so|but)")


def _plain_login(request: str) -> tuple[re.Match | None, re.Match | None]:
    """A login in plain words without ":" or digits, such as: log in with user name asha and password river-stone."""
    def says(m: re.Match) -> bool:
        return not _NOT_A_VALUE.fullmatch(_value(m)[0])

    users = [m for m in _USER.finditer(request) if says(m)]
    for secret in filter(says, _PASSWORD.finditer(request)):
        user = next((u for u in users if 0 <= secret.start() - _value(u)[2] <= 20 or 0 <= u.start() - _value(secret)[2] <= 20), None)
        named = secret[0][: secret.start("link") - secret.start()]
        other = not named.isascii() and _value(secret)[0].isascii()  # Latin letters after a word for "password" in another script
        if user or other or SIGN_IN.search(request) or SIGN_UP.search(request):
            return user, secret
    return None, None


def take_login(request: str, meaning: str = "", keep_name: bool = False) -> tuple[str, tuple[str, str] | None]:
    """(request without the login, (user name, password) or None)."""
    user = next((m for m in _USER.finditer(request) if re.search(r"\d|@", _value(m)[0]) or m["link"].strip()), None)
    secret = next((m for m in _PASSWORD.finditer(request) if user or m["link"].strip() or re.search(r"[\d@#$%&*!^]", _value(m)[0])), None)
    if secret is None:
        plain, secret = _plain_login(request)
        user = user or plain
    if secret is None:
        return request, None
    password, *_ = _value(secret)
    if user is None:  # in another language, or without the word "email"
        user = re.search(r"(?P<q>(?P<s>(?P<v>[\w.+-]+@[\w-]+(?:\.[\w-]+)+)))", request)
    name = _value(user)[0] if user else ""
    clean = request
    parts = [p.strip() for p in re.split(r"[.;\n]\s+|\bthen\b|\band\b", meaning or request)]
    if next((bool(SIGN_UP.match(p)) for p in parts if SIGN_UP.match(p) or SIGN_IN.match(p)), keep_name):
        # A new account: its user name goes into the form like any other detail. Only the password is private.
        a, b = _value(secret)[1:]
        clean = clean[:a] + "[kept private]" + clean[b:]
        return (clean.replace(password, "[kept private]") if len(password) >= 4 else clean), (name, password)
    # From the back, so that earlier positions stay right.
    cuts = [(*_value(secret)[1:], "[kept private]")] + ([(*_value(user)[1:], "[kept private]")] if user else [])
    for start, end, shown in sorted(cuts, reverse=True):
        clean = clean[:start] + shown + clean[end:]
    clean = clean.replace(password, "[kept private]") if len(password) >= 4 else clean
    return clean, (name, password) if name else None
