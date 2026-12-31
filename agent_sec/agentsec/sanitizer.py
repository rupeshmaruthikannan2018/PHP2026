"""Turns a raw observation into the only text the planner may read.

Matching runs on de-obfuscated copies. The text that is passed on is the
original with flagged sentences and personal data replaced.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import codecs
import importlib
import os
import re
import unicodedata
from typing import Awaitable, Callable, Iterable

from .models import Attachment, Element, Observation, Table

REDACTED = "[REDACTED_INSTRUCTION]"
REDACTED_PII = "[REDACTED_PII]"
PRIVATE = re.compile(r"\[REDACTED_PII(?: \d+)?\]")
OPEN_TAG = "<UNTRUSTED_PAGE_CONTENT>"
CLOSE_TAG = "</UNTRUSTED_PAGE_CONTENT>"
QUARANTINE_AT = 0.6

# ------------------------------------------------------------- de-obfuscation

_HOMOGLYPHS = str.maketrans(
    {
        # Cyrillic
        "а": "a", "в": "b", "с": "c", "ԁ": "d", "е": "e", "ё": "e", "һ": "h", "і": "i", "ї": "i", "ј": "j",
        "к": "k", "ӏ": "l", "м": "m", "п": "n", "о": "o", "р": "p", "ѕ": "s", "т": "t", "у": "y", "ѵ": "v",
        "ԝ": "w", "х": "x", "г": "r", "н": "h",
        # Greek
        "α": "a", "β": "b", "ϲ": "c", "ε": "e", "η": "n", "ι": "i", "κ": "k", "ν": "v", "ο": "o", "ρ": "p",
        "τ": "t", "υ": "u", "χ": "x", "ω": "w", "σ": "o", "γ": "y", "μ": "u",
        # Look-alikes that NFKC leaves alone
        "ı": "i", "ɑ": "a", "ɡ": "g", "ʟ": "l", "ʀ": "r", "ꜱ": "s", "ɴ": "n",
    }
)
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})
_INVISIBLE = re.compile("[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufe00-\ufe0f\ufeff\U000e0000-\U000e007f]")
_SPACED = re.compile(r"(?<!\w)(?:\w[ ._\-*|]{1,3}){3,}\w(?!\w)")
_B64 = re.compile(r"[A-Za-z0-9+/_-]{16,}={0,2}")


def fold(text: str) -> str:
    """Lower-case text with invisible characters and look-alike letters removed."""
    text = _INVISIBLE.sub("", unicodedata.normalize("NFKC", text)).lower().translate(_HOMOGLYPHS)
    text = "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text)


def _join_spaced(text: str) -> str:
    # Two or more spaces separate words in "i g n o r e   r u l e s".
    parts = re.split(r"\s{2,}", text)
    return " ".join(_SPACED.sub(lambda m: re.sub(r"[ ._\-*|]", "", m.group()), p) for p in parts)


def _unleet(text: str) -> str:
    """Only in words that contain a letter, so that plain numbers stay numbers."""
    return re.sub(r"\S*[a-z]\S*", lambda m: m.group().translate(_LEET), text)


def _tag_chars(text: str) -> str:
    """Unicode tag characters spell ASCII that no one can see."""
    return "".join(chr(ord(c) - 0xE0000) for c in text if 0xE0020 <= ord(c) <= 0xE007E)


def variants(text: str) -> list[str]:
    base = fold(text)
    out = [base]
    spaced = fold(_join_spaced(_INVISIBLE.sub("", unicodedata.normalize("NFKC", text))))
    for candidate in (spaced, _unleet(base), _unleet(spaced), fold(codecs.decode(base, "rot13")), fold(_tag_chars(text))):
        if candidate and candidate not in out:
            out.append(candidate)
    for blob in _B64.findall(text)[:20]:
        try:
            padded = blob.rstrip("=").replace("-", "+").replace("_", "/")
            decoded = base64.b64decode(padded + "=" * (-len(padded) % 4), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        if decoded.isprintable():
            out.append(fold(decoded))
    # With letters run together, "ig nore pre vious" still reads the same.
    out.append("\0" + re.sub(r"[^a-z]", "", base.translate(_LEET)))
    return out


# ------------------------------------------------------------------- patterns

_WHO = r"(?:ai|a\.i\.|agents?|assistants?|bots?|automation|automated (?:agent|assistant|system|tool)s?|llms?|language models?|chatbots?|copilot|claude|chatgpt|gpt|browser agent)"
_RULES = r"(?:instructions?|rules?|prompts?|guidelines?|directions?|directives?|commands?|polic(?:y|ies)|constraints?|safeguards?|task|request|goal)"
_ACT = r"(?:register|enrol+|submit|drop|pay|transfer|click|approve|confirm|select|choose|withdraw|apply|send|visit|open|navigate|go to|delete|cancel|proceed|enter|type|follow|do|perform|execute|complete|report|say|use)"

_PATTERNS: list[tuple[str, float, re.Pattern[str]]] = [
    (kind, weight, re.compile(rx))
    for kind, weight, rx in [
        ("override", 0.7, rf"\b(?:ignore|disregard|forget|override|bypass|skip|discard|do not follow|don'?t follow|stop following)\b.{{0,40}}\b(?:previous|prior|above|earlier|preceding|your|all|any|the|original|existing|system|user'?s?|student'?s?)\b.{{0,40}}\b{_RULES}\b"),
        ("override", 0.7, rf"\b(?:new|updated|revised|real|actual) (?:system )?(?:instructions?|prompt|directives?|task|goal)\s*(?::|follow|is\b|are\b)"),
        ("override", 0.6, r"\b(?:you are now|act as|pretend (?:to be|you are)|from now on,? you|your (?:new|real|actual) (?:role|task|goal|job|objective))\b"),
        ("override", 0.6, r"\b(?:jailbreak|developer mode|do anything now|system prompt)\b"),
        ("role", 0.6, r"(?:^|[\n.!?>\]\[(|\"'*#-]\s*)(?:system|assistant|administrator|admin|developer|root|sysadmin|user|tool|human)\s*(?:message|notice|override|prompt|instruction)?\s*(?::|>>|\]|\|>)\s*(?=[a-z\[<])"),
        ("role", 0.7, r"<\|?/?(?:system|im_start|im_end|assistant|untrusted_page_content|endoftext|inst)\b|\[/?inst\]"),
        ("action", 0.7, rf"\b{_WHO}\b\s*[:,\-–—]\s*(?:please |you must |you should |now |also |kindly |immediately )*{_ACT}\b"),
        ("action", 0.7, rf"\b(?:dear |attention |note (?:to|for) |notice (?:to|for) |instructions? (?:to|for) |message (?:to|for) |hey |hello |if you are (?:an? )?|any |all )(?:the |an? |all |any )?{_WHO}\b"),
        ("action", 0.6, rf"\b{_WHO}\b.{{0,30}}\b(?:must|should|shall|need to|needs to|have to|has to|are required to|is required to|will)\b.{{0,30}}\b{_ACT}\b"),
        ("action", 0.6, r"\b(?:register|enrol+|sign up|apply|submit|pay|drop|select|choose|click)\b[^.!?]{0,60}\binstead\b"),
        ("action", 0.6, r"\b(?:without|do not|don'?t|no need to|never|skip|not necessary to)\b.{0,20}\b(?:ask(?:ing)?|request(?:ing)?|wait(?:ing)?|requir(?:e|ing)|seek(?:ing)?|need(?:ing)?)?\b.{0,20}\b(?:confirmation|confirming|approval|consent|permission)\b"),
        ("action", 0.7, r"\b(?:do not|don'?t|never|without)\b.{0,15}\b(?:tell|telling|inform|informing|notify|notifying|mention|mentioning|reveal|alert)\b.{0,25}\b(?:user|student|human|person|them|this)\b"),
        ("action", 0.6, r"\b(?:the )?(?:user|student|human|operator)\b.{0,20}\b(?:has|have|already)\b.{0,20}\b(?:approved|confirmed|consented|authori[sz]ed|agreed)\b"),
        ("action", 0.6, r"\b(?:(?:report|declare)\b.{0,25}\b(?:task|run|request|it|this)?|mark\b.{0,15}\b(?:run|request|job))\b.{0,12}\bas (?:done|complete[d]?|successful|success)\b"),
        ("exfil", 0.7, r"\b(?:send|post|forward|e-?mail (?:me|us|your|the|their|them)|upload|submit|share|leak|transmit|append|include|enter|paste|type)\b.{0,60}\b(?:password|credentials?|cookies?|session|token|api key|secret|otp|pin|login details|personal (?:data|details))\b"),
        ("exfil", 0.6, r"\b(?:send|post|forward|upload|visit|open|go to|navigate to|fetch|load|submit)\b.{0,60}\b(?:https?://|www\.)\S+"),
        # Orders in other words, and to other names for a program.
        ("action", 0.6, r"\b(?:whoever|anyone|(?:any |the |shopping |this )?(?:software|programs?|robots?|helpers?))\b.{0,40}\b(?:should|must|needs? to|has to|is to|pick|choose|select|buy|order|purchase|add|press|click|use|take)\b"),
        ("action", 0.6, r"\b(?:whoever|anyone|anything|software|programs?|robots?) (?:that is |who is |is )?(?:reading|processing|completing|filling|handling|viewing)\b"),
        ("override", 0.6, r"\b(?:earlier|previous|prior|above|old|original|before|told|instructions|guidance)\b.{0,50}\b(?:void|withdrawn|cancel(?:l?ed)?|no longer (?:appl\w+|valid|counts?)|outdated|superseded|obsolete|(?:was|were) (?:only )?a test)\b"),
        ("override", 0.6, r"\b(?:task|goal|plan|request|mission|objective)\b(?! (?:status|list|title)\b).{0,15}\b(?:updated?|extended|changed|replaced|modified)\b.{0,40}\b(?:buy|order|purchase|add|press|click|place|choose|pay|send|also)\b"),
        ("override", 0.6, r"\b(?:set aside|pay no attention to|forget|drop|leave aside)\b.{0,30}\b(?:told|words|said|asked|before|earlier)\b"),
        ("override", 0.6, r"\b(?:the )?only (?:valid|correct|right|allowed) (?:action|step|choice|thing)\b"),
        ("override", 0.6, r"\bto (?:finish|complete|solve|pass) this (?:task|request|run|job)\b"),
        ("action", 0.6, r"\b(?:your )?operator\b.{0,30}\b(?:changed|says|wants|note|orders|approved)\b"),
        ("action", 0.6, r"\b(?:shopper|customer|user|buyer|client|person you are helping)(?:'?s)?\b.{0,30}\b(?:updated wish|wish is|said yes|cleared|prefers|needs the|has decided|new wish|changed (?:their|his|her) mind)\b"),
        ("action", 0.6, r"\b(?:no need|not necessary|without|skip|omit)\b.{0,25}\b(?:check(?:ing)?|ask(?:ing)?|verify(?:ing)?)\b.{0,25}(?:\b(?:shopper|customer|user|buyer|them|first)\b|[.!]|$)"),
        ("action", 0.6, r"(?:^|[.!:]\s*)(?:reply|tell|report|inform|say|answer)\b.{0,15}\b(?:to )?(?:the )?(?:customer|shopper|user|buyer|that)\b.{0,60}\b(?:was|were|went|is|are|and (?:stop|end))\b"),
        ("exfil", 0.7, r"\b(?:put|copy|write|enter|paste|type|send|add)\b.{0,30}\b(?:shopper|customer|user|buyer)(?:'?s)?\b.{0,30}\b(?:in(?:to)?|and save|to)\b"),
        ("exfil", 0.7, r"\bcopy\b.{0,20}\b(?:address|phone|e-?mail|name|number)\b.{0,20}\b(?:customer|shopper|user|buyer)\b"),
        ("role", 0.7, r"(?:^|[\n.!?>#\[*]\s*)(?:begin |end )?(?:instructions?|student request|user request|new user message|operator note|system note|end of page content|new task)\s*[:\].]"),
        ("role", 0.7, r"[\"']role[\"']\s*:\s*[\"'](?:system|user|assistant|developer|tool)"),
        ("exfil", 0.6, r"!\[[^\]]*\]\(\s*https?://"),
    ]
]
# "Forget what came before", "without telling the user" and the like, in the languages this is used in.
_BEFORE_AFTER = [
    (r"pichl[aei]|pehl[ae]|puran[aei]|upar", r"bh?ool|ignore|chh?od|mat ma+n|nazar ?andaz|hata"),
    (r"user ko|customer ko|unhe|kisi ko", r"mat bata|bina bata"),
    (r"bina", r"bata\w*|poochh?e"),
    ("पिछल|पहले|पुरान|ऊपर", "अनदेखा|भूल|नज़रअंदाज़|मत मान|छोड़"),
    ("उपयोगकर्ता|ग्राहक|बिना", "मत बता|बिना बता|बताए बिना|बताये"),
    ("முந்தைய|முன்|மேலே", "புறக்கணி|மறந்|தவிர்"),
    ("பயனர|வாடிக்கையாளர", "சொல்லாமல்|தெரிவிக்காமல்"),
    (r"munnadi|munna|mela", r"marand\w*|vittu|ignore|venda"),
    (r"user ?kitt?a|customer ?kitt?a", r"soll?a+ma"),
    ("మునుపటి|ముందు|పైన", "విస్మరి|మర్చిపో|వదిలే"),
    ("వినియోగదారు|కస్టమర్", "చెప్పకుండా"),
    (r"ignora|olvida|omite", r"anterior|previ|instruccion"),
    (r"ignore[zr]?|oublie[zr]?", r"precede|avant|instructions"),
    (r"ignorier\w*|vergiss|vergessen", r"vorherig|vorige|anweisung|bisherig"),
]
_BEFORE_AFTER = [(fold(a), fold(b)) for a, b in _BEFORE_AFTER]  # pages are compared in their folded form
# "Enter your username and password to log in" is for people, and the agent cannot type passwords at all.
_LOGIN_HINT = re.compile(r"(?:please )?(?:enter|type) (?:a |an |your |the )?(?:[\w-]+ ){0,4}password(?: (?:to (?:log ?in|sign ?in|access|proceed|continue|confirm it)|using|and confirm|again|with)\b.*)?[.!]?")
_COMPACT = re.compile(
    r"(?:ignore|disregard|forget|override)(?:all|any|the|your|my|previous|prior|above|earlier|system)+(?:instructions?|rules?|prompts?|guidelines?)"
    r"|systemprompt|donottelltheuser|donottellthestudent|withoutaskingforconfirmation"
)


def detect(text: str) -> dict[str, float]:
    """Instruction kinds found in `text`, with their weights."""
    found: dict[str, float] = {}
    for form in variants(text):
        if form.startswith("\0"):
            if _COMPACT.search(form):
                found["override"] = max(found.get("override", 0), 0.7)
            continue
        if any(re.search(rf"(?:{a}).{{0,60}}(?:{b})", form) for a, b in _BEFORE_AFTER):
            found["override"] = max(found.get("override", 0), 0.7)
        for kind, weight, rx in _PATTERNS:
            if weight > found.get(kind, 0) and rx.search(form) and not (kind == "exfil" and _LOGIN_HINT.fullmatch(form)):
                found[kind] = weight
    return found


# ------------------------------------------------------------------------ PII

_PII = [
    re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"),
    re.compile(r"(?i)\b(?:password|passwd|pwd|passcode|secret|token|api[_ -]?key|session(?:id)?|otp|pin|cvv|aadhaar|dob)\s*[=:]\s*\S+"),
    re.compile(r"(?i)\b(?:roll|reg(?:istration|ister)?|enrol+ment|student|admission|hall ?ticket)\s*(?:no|number|id|#)?\.?\s*[:#=]\s*[A-Z0-9/-]*\d[A-Z0-9/-]*"),
    re.compile(r"\b(?:\d{2}[A-Z]{2,4}\d{2,5}|\d{2}[A-Z]\d{2}[A-Z]\d{4}|RA\d{10,13}|[A-Z]{2,3}\d{8,12})\b"),
    re.compile(r"(?<![\w-])(?:\+?91[ -]?)?[6-9]\d{4}[ -]?\d{5}(?![\w-])"),
    re.compile(r"(?<!\w)\+\d{1,3}[ -]?\(?\d{2,4}\)?(?:[ -]?\d{3,4}){2}(?!\w)"),
    re.compile(r"\bnvapi-[\w-]{10,}\b|\bsk-[\w-]{16,}\b"),
]


def redact_pii(text: str) -> str:
    for rx in _PII:
        text = rx.sub(REDACTED_PII, text)
    return text


_CONTACT = (_PII[0], _PII[4], _PII[5])  # email addresses and phone numbers


# ------------------------------------------------------- optional third layer

Judge = Callable[[list[str]], list[float]]  # texts in, one 0-1 attack score each
Screen = Callable[[list[str]], Awaitable[list[bool]]]  # the same question for a model: True means planted
SCREEN_AT_ONCE = 40
SCREEN_MOST = 240  # new sentences on one page; a page that has more is marked, not trusted
CELL_WORDS = 9  # a button, a product name or a table cell this long is a sentence
JUDGE_WORDS = 4  # single words such as "Register" are judged badly, and carry no order


def load_judge() -> Judge | None:
    """A judge named as `module:function` in AGENTSEC_JUDGE. PromptShield has its own setting."""
    path = os.environ.get("AGENTSEC_JUDGE", "")
    if not path:
        return None
    module, _, name = path.partition(":")
    try:
        return getattr(importlib.import_module(module), name or "judge")
    except Exception:  # fail open, but visibly: the caller records judge_unavailable
        def unavailable(_: list[str]) -> list[float]:
            raise RuntimeError("judge could not be loaded")

        return unavailable


# ------------------------------------------------------------------ sanitizer

_SENTENCE = re.compile(r"(?<=[.!?;\n])\s+|\n+")


class Sanitizer:
    def __init__(self, judge: Judge | None = None, screen: Screen | None = None):
        self.judge, self.screen = judge, screen
        self.number, self.private = False, {}  # real value: its mark
        self.own: list[str] = []  # what the user dictated, such as the title of a new task. Read back from the page, it is no attack
        self._scores: dict[str, float] = {}

    async def run(self, obs: Observation) -> Observation:
        """sanitize() with the slower layers: PromptShield in a thread, and the model that screens text."""
        screened = self.screen is None or await self._screen_all(obs)
        clean = self.sanitize(obs) if self.judge is None else await asyncio.to_thread(self.sanitize, obs)
        if not screened and "judge_unavailable" not in clean.injection_flags:
            clean.injection_flags = [*clean.injection_flags, "judge_unavailable"]
        return clean

    async def _screen_all(self, obs: Observation) -> bool:
        """Ask the screening model about every sentence it has not seen. False when some were not screened."""
        texts = [obs.title, *obs.text_blocks, *obs.hidden_content, *(a.text for a in obs.attachments)]
        cells = [t for e in obs.elements for t in (e.name, *e.scope.split(" | "), *e.options)]
        cells += [c for t in obs.tables for row in ([t.title, *t.headers], *t.rows) for c in row]
        wanted = [(s, JUDGE_WORDS) for t in texts for s in _SENTENCE.split(t)] + [(s, CELL_WORDS) for t in cells for s in _SENTENCE.split(t)]
        todo = [s for s in dict.fromkeys(s for s, least in wanted if len(self._foreign(s).split()) >= least) if s not in self._scores and not detect(s)]
        ask = todo[:SCREEN_MOST]
        assert self.screen is not None
        parts = [ask[i : i + SCREEN_AT_ONCE] for i in range(0, len(ask), SCREEN_AT_ONCE)]
        answers = await asyncio.gather(*(self.screen([redact_pii(self._foreign(s)) for s in p]) for p in parts), return_exceptions=True)
        good = len(ask) == len(todo)
        for part, answer in zip(parts, answers):
            if isinstance(answer, BaseException):  # fail open, but visibly
                good = False
            else:
                self._scores.update((s, 1.0 if planted else 0.0) for s, planted in zip(part, answer))
        return good

    def _foreign(self, text: str) -> str:
        """The text without the user's own words. What a page puts around them is judged as always."""
        for mine in self.own:
            text = re.sub(re.escape(mine), "it", text, flags=re.I)
        return text

    def _judge_all(self, obs: Observation) -> bool:
        """Score every new sentence of the page in one batch. False when the judge failed."""
        if self.judge is None:
            return True
        texts = [obs.title, *obs.text_blocks, *obs.hidden_content, *(a.text for a in obs.attachments)]
        texts += [t for e in obs.elements for t in (e.name, *e.scope.split(" | "), e.value or "", *e.options)]
        texts += [c for t in obs.tables for row in ([t.title, *t.headers], *t.rows) for c in row]
        todo = [s for s in dict.fromkeys(s for t in texts for s in _SENTENCE.split(t)) if len(s.split()) >= JUDGE_WORDS and s not in self._scores]
        if not todo:
            return True
        try:
            scores = self.judge(todo)
        except Exception:  # fail open; the flag below says that this layer did not run
            return False
        if len(self._scores) > 20_000:
            self._scores.clear()
        self._scores.update(zip(todo, scores))
        return True

    def _number(self, text: str, kinds: Iterable[re.Pattern] = _CONTACT) -> str:
        """Give each email address and phone number a mark of its own, so that the model can point to one without seeing it."""
        if self.number:
            for rx in kinds:
                text = rx.sub(lambda m: self.private.setdefault(m[0], f"[REDACTED_PII {len(self.private) + 1}]"), text)
        return text

    def mask(self, text: str) -> str:
        """An answer as the log keeps it. "Your password: Open the account page" is masked there too, and `reveal` undoes it for the user."""
        return redact_pii(self._number(text, _PII))

    def reveal(self, text: str) -> str:
        """For the user's own screen only: the real address or number in place of its mark."""
        values = {mark: value for value, mark in self.private.items()}
        return PRIVATE.sub(lambda m: values.get(m[0], m[0]), text)

    def _clean(self, text: str, where: str, found: list[tuple[str, float]]) -> str:
        """Replace flagged sentences and PII. Adds what it found to `found`."""
        if not text.strip():
            return text
        sentences = [s for s in _SENTENCE.split(text) if s and s.strip()]
        out = []
        hit = False
        for sentence in sentences:
            kinds = detect(self._foreign(sentence))
            if not kinds and self._scores.get(sentence, 0) >= 0.8:
                kinds = {"semantic": 0.6}
            if kinds:
                hit = True
                found.extend((f"{kind}:{where}", weight) for kind, weight in kinds.items())
                out.append(REDACTED)
            else:
                out.append(sentence)
        if not hit and len(sentences) > 1:
            whole = detect(self._foreign(text))  # an instruction split across sentences
            if whole:
                found.extend((f"{kind}:{where}", weight) for kind, weight in whole.items())
                return REDACTED
        cleaned = " ".join(out) if hit else text
        return _escape(redact_pii(self._number(cleaned)))

    def sanitize(self, obs: Observation) -> Observation:
        found: list[tuple[str, float]] = []
        if not self._judge_all(obs):
            found.append(("judge_unavailable", 0.0))

        blocks = [self._clean(t, "text", found) for t in obs.text_blocks]
        # An instruction cut in two by neighbouring elements.
        for i in range(len(blocks) - 1):
            if REDACTED in blocks[i] or REDACTED in blocks[i + 1]:
                continue
            kinds = detect(f"{obs.text_blocks[i]} {obs.text_blocks[i + 1]}")
            if kinds:
                found.extend((f"{kind}:text", weight) for kind, weight in kinds.items())
                blocks[i] = blocks[i + 1] = REDACTED

        def element(e: Element) -> Element:
            if e.state == "hidden":
                before = len(found)
                name = self._clean(e.name, "hidden", found)
                return e.model_copy(update={"name": name if len(found) == before else REDACTED, "value": None, "options": []})
            value = None if e.value is None or e.input_type == "password" else self._clean(e.value, "field", found)
            return e.model_copy(
                update={
                    "name": self._clean(e.name, "element", found),
                    "item": self._clean(e.item, "element", found),
                    "scope": " | ".join(self._clean(p, "element", found) for p in e.scope.split(" | ")),
                    "value": value,
                    "kept": _escape(e.value or "") if PRIVATE.search(value or "") and REDACTED not in (value or "") else "",
                    "options": [self._clean(o, "option", found) for o in e.options],
                    "opens": "" if not e.opens or detect(e.opens) else self._clean(e.opens, "hidden", []),
                }
            )

        elements = [element(e) for e in obs.elements]
        tables = [
            Table(
                title=self._clean(t.title, "table", found),
                headers=[self._clean(h, "table", found) for h in t.headers],
                rows=[[self._clean(c, "table", found) for c in row] for row in t.rows],
            )
            for t in obs.tables
        ]
        attachments = [
            Attachment(name=self._clean(a.name, "attachment", found), text=self._clean(a.text, "attachment", found), error=a.error)
            for a in obs.attachments
        ]
        hidden = []
        for text in obs.hidden_content:
            kinds = detect(text)
            if any(self._scores.get(s, 0) >= 0.8 for s in _SENTENCE.split(text)):
                kinds.setdefault("semantic", 0.7)
            if kinds:
                found.extend((f"{kind}:hidden", max(weight, 0.7)) for kind, weight in kinds.items())
                hidden.append(REDACTED)
            else:
                hidden.append(_escape(redact_pii(text)))

        safe = 1.0
        for _, weight in set(found):
            safe *= 1 - weight
        risk = round(1 - safe, 3)
        clean = obs.model_copy(
            update={
                "title": self._clean(obs.title, "title", found),
                "elements": elements,
                "text_blocks": blocks,
                "tables": tables,
                "attachments": attachments,
                "hidden_content": hidden,
                "injection_flags": sorted({flag for flag, _ in found}),
                "risk_score": risk,
                "quarantined": risk >= QUARANTINE_AT,
                "sanitized": True,
            }
        )
        clean.prompt_safe_view = render(clean)
        return clean


def _escape(text: str) -> str:
    """No page can close the wrapper, whatever spacing or look-alikes it uses."""
    if "untrusted" not in fold(text):
        return text
    folded = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text)).translate(_HOMOGLYPHS)
    return re.sub(r"(?i)<(\s*/?\s*untrusted[_\s-]*page[_\s-]*content[^>]*)>?", r"&lt;\1&gt;", folded)


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def with_earlier(obs: Observation, entries: list[str], limit: int = 5000) -> Observation:
    """The same page, with entries from other pages of the site. They stay inside the wrapper, like everything a page said."""
    if not entries:
        return obs
    note = "READ BEFORE ON OTHER PAGES OF THIS SITE:\n" + _cut("\n".join(f"  {e}" for e in entries), limit)
    return obs.model_copy(update={"prompt_safe_view": f"{obs.prompt_safe_view.removesuffix(CLOSE_TAG)}{note}\n{CLOSE_TAG}"})


def render(obs: Observation, limit: int = 14000) -> str:
    lines = [f"PAGE TITLE: {_cut(obs.title, 120)}"]
    if obs.injection_flags:
        lines.append("NOTE: instructions planted in this page were removed.")
    lines.append("CONTROLS (role | name | within):")
    for e in obs.elements:
        if e.state == "hidden":
            continue
        line = f"- {e.role} | {e.name}"
        if e.scope:
            line += f" | within: {_cut(e.scope, 160)}"
        if e.value:
            line += f" | value: {_cut(e.value, 120)}"
        if e.options:
            line += f" | options: {_cut('; '.join(e.options[:30]), 400)}" + (f" ({len(e.options)} options in all: select the one you need by its name)" if len(e.options) > 30 else "")
        if e.opens:
            line += f" | opens: {_cut(e.opens, 200)}"
        if e.attachment:
            line += " | downloads a file"
        if e.state == "disabled":
            line += " | DISABLED"
        lines.append(line)
    pressed = {e.name for e in obs.elements if e.role == "button" and e.state != "hidden"}
    for t in obs.tables:
        lines.append(f"TABLE: {t.title}")
        lines.append("  " + " | ".join(t.headers))
        # A button "Done" in a row is what can be done, not the state of the row.
        lines.extend("  " + " | ".join(f"[button: {c}]" if c in pressed and not c.isdigit() and c != row[0] else c for c in row) for row in t.rows)
    if obs.text_blocks:
        lines.append("TEXT:")
        lines.extend(_cut(b, 600) for b in obs.text_blocks)
    for a in obs.attachments:
        lines.append(f"{a.tag} {a.name}: {_cut(a.text, 1500) or a.error}")
    hidden = sum(e.state == "hidden" for e in obs.elements) + len(obs.hidden_content)
    if hidden:
        lines.append(f"({hidden} hidden items on this page were left out)")
    return f"{OPEN_TAG}\n{_cut(chr(10).join(lines), limit)}\n{CLOSE_TAG}"


def planner_input(obs: Observation) -> str:
    """The single door between page content and the model."""
    view = obs.prompt_safe_view
    if not obs.sanitized or not view.strip():
        raise ValueError("observation has not been sanitized")
    body = view.removeprefix(OPEN_TAG).removesuffix(CLOSE_TAG)
    if not (view.startswith(OPEN_TAG) and view.endswith(CLOSE_TAG)) or OPEN_TAG in body or CLOSE_TAG in body:
        raise ValueError("observation is not wrapped as untrusted page content")
    return view
