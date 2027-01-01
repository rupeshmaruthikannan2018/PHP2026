"""Requests for any website: "list the kettles, add two blue mugs to my cart and delete my old chair".

The request is split into parts by the user's own words, before any page is read. Each part names
one kind of change, and nothing else may be changed while that part is being worked on.
"""

from __future__ import annotations

import re
import unicodedata

from . import domain
from .models import Goal, Task
from .request import SIGN_IN, SIGN_UP
from .sanitizer import fold

CART = r"(?:cart|bag|basket|trolley)"
_CODES = "aed|ars|aud|bdt|bgn|brl|cad|chf|clp|cny|cop|czk|dkk|egp|eur|gbp|hkd|huf|idr|ils|inr|jpy|kes|krw|kwd|lkr|mad|mxn|myr|ngn|nok|npr|nzd|omr|pen|php|pkr|pln|qar|ron|rub|sar|sek|sgd|thb|try|twd|uah|usd|vnd|zar"
_SIGNS = "$¢£¤¥֏؋৲৳૱௹฿៛\u20a0-\u20cf﷼＄￠￡￥￦"
MARK = rf"(?:(?:r|us|a|c|hk|s|nt)?[{_SIGNS}]|\b(?:{_CODES}|rs|rm|kr|lei|rupees?|dollars?|euros?|pounds?)\b\.?|z[łl]\b|k[čc]\b|ft\b|руб\b\.?)"  # of any currency, before or after the amount
AMOUNT = r"\d{1,3}(?:[ '’\u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?(?!\d)|\d(?:[\d.,]*\d)?"
_QUOTED = re.compile(r"\"([^\"]+)\"|“([^”]+)”|(?<!\w)'([^']+)'(?!\w)")
_NUMBERS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve".split())}

# What a part of a request asks for. The first match at its start wins.
_ASKS = [
    ("signup", SIGN_UP.pattern),
    ("signin", SIGN_IN.pattern + r"(?! page)"),
    ("find", r"(?:take|bring|get) me (?:back )?to\b|navigate\b|scroll\b"),
    ("tick", r"(?:mark|set)\b.*\bas (?:not |un)?(?:completed?|done|finished|checked|incomplete|open)\b|(?:un)?tick\b(?! the box)|check off\b|uncheck\b|(?:complete|finish) (?:the |my )?(?:task|to-?do)\b"),
    ("cart_remove", rf"(?:remove|delete|take|clear|empty|drop)\b.*\b{CART}\b"),
    ("cart_update", rf"(?:change|update|set|increase|decrease|reduce|raise|make)\b.*\b(?:quantity|qty)\b"),
    ("cart_update", rf"(?:change|update|set|increase|decrease|reduce)\b.*\b{CART}\b"),
    ("cart_add", rf"(?:add|put|place|throw|get)\b.*\b(?:to|in|into|on)\b.*\b{CART}\b|{CART} "),
    ("submit", r"pay\b(?: off)?\s+(?!(?:with|by|using|at|via|on|for|it|now|then|and|the (?:total|order)|my (?:order|cart))\b)\S"),  # a bill or a person, not a cart
    ("order", r"(?:place (?:the |an |my |a )?order|check ?out|buy|purchase|order|pay)\b"),
    ("read", r"(?:list|make (?:me )?a (?:list|table)|show|tell|display|give me|what|which|how|who|when|where|why|is|are|does|do i|did|can i|compare|count|summari[sz]e|read|get me)\b"),
    ("create", r"(?:open|start|begin|file|log|raise) (?:a|an|one|another) (?:new )?(?:\w+ ){0,2}(?:ticket|issue|case|discussion|thread|topic|enquiry|inquiry|dispute)\b"),
    ("find", r"(?:find|search|look|open|go to|go|visit|check|see|view|browse|choose|pick|select)\b"),
    ("delete", r"(?:delete|remove|trash|discard|cancel|clear)\b"),
    ("submit", r"(?:add|save|put)\b.*\b(?:wish ?list|favou?rites|watch ?list)\b"),
    ("create", r"(?:create|add|make|new|post|publish|write|list (?:my|a|an) .*\bfor sale)\b"),
    ("edit", r"(?:edit|change|update|rename|set|mark|move|increase|decrease|reduce|raise|correct|fix)\b"),
    ("submit", r"(?:submit|send|fill|contact|message|subscribe|unsubscribe|sign up|book|reserve|apply|register|comment|reply|review|rate|follow|like|share|request|report|join|vote|upload|log a|raise a|complain|renew|extend|schedule|reschedule|postpone|recharge|top up|rent|hire|donate|transfer|withdraw|claim|activate|deactivate|enable|disable|turn (?:on|off)|accept|decline|confirm|rsvp|check in|invite|assign|reassign|close|reopen|resolve|escalate|archive|restore|approve|reject|answer the|put\b.*\bon hold|take over|enrol+|sign me up)\b"),
]
_FILLER = re.compile(r"^(?:(?:please|kindly|also|then|next|now|finally|first|firstly|after that|and|just|so|ok|okay|can you|could you|would you|will you|i want you to|i want to|i would like (?:you )?to|i'?d like (?:you )?to|i need (?:you )?to|help me(?: to)?|let'?s|go and|go ahead and|try to)\b[\s,]*)+")
_BREAK = re.compile(r"\s*[;\n]+\s*|[.!?]\s+(?=\S)|\s*,?\s+(?:and then|then|after that|and|&)\s+|\s*,\s*", re.I)

# What a control does, read from the start of its label.
_LABELS = [
    ("account", r"(?:log|sign) ?(?:out|off)|(?:close|deactivate|delete|remove) (?:my |your )?account|change password"),
    ("order", r"(?:buy|purchase|pay|order(?! (?:history|details?|status|tracking|numbers?|summary|list|info\w*)\b)|check ?out|(?:place|submit|complete|confirm|review)(?: \w+)? order|(?:proceed|continue|go) to (?:buy|check ?out|pay\w*)|make payment|subscribe (?:&|and) save)\b"),
    ("cart_add", rf"(?:add|put|move)\b.*\b(?:to|in|into)\b.*\b{CART}\b|add {CART}\b|quick add\b"),
    ("cart_remove", rf"(?:remove|delete)\b.*\b{CART}\b|(?:empty|clear)\b.*\b{CART}\b"),
    ("other", r"(?:add|save|move)\b.*\b(?:wish ?list|favou?rites?|watch ?list|compare|for later)\b|(?:subscribe|unsubscribe|follow|like|share|rate|donate|book|reserve|join|vote|invite|report|transfer|withdraw|register|enrol+|sign ?up|send money)\b"),
    ("delete", r"(?:delete|remove|trash|discard|cancel|erase|destroy)\b"),
    ("create", r"(?:create|add|new|post|publish)\b"),
    ("edit", r"(?:edit|update|change|rename|save|set|increase|decrease|modify)\b"),
    ("commit", r"(?:submit|send|confirm|proceed|continue|finish|done|yes|place|apply|next step)\b"),
]

ALLOWED = {
    "read": {""},
    "cart_add": {"cart_add", "edit", "commit", ""},
    "cart_update": {"edit", "cart_add", "commit", ""},
    "cart_remove": {"cart_remove", "delete", "commit", ""},
    "create": {"create", "edit", "commit", ""},
    "edit": {"edit", "commit", ""},
    "tick": {"edit", "commit", ""},
    "delete": {"delete", "commit", ""},
    "order": {"order", "cart_add", "edit", "commit", ""},
    "submit": {"create", "edit", "commit", ""},
    "signup": {"create", "commit", ""},
    "signin": set(),
}
_STOP = set(
    "a an the my your our me i it its this that these those them one some any all every each of to in into on onto from for with and or at by as is are be please new item items product products"
    " thing things entry entries called named titled name price cost costing costs worth quantity qty stock rs inr rupees dollars usd eur under below over above less more than up max maximum minimum"
    " everything cheapest cheaper lowest least expensive most dearest priciest costliest highest first site website shop store page list cart bag basket trolley available piece pieces unit units pack about which have has"
    " find search look open go visit check see view browse choose pick select show add put buy order purchase remove delete take place get checkout pay then also set change update edit rename mark make"
    .split()
)
PRONOUN = re.compile(r"^(?:it|this|that|them|these|those|the same|same|one)?$")


def action_class(label: str) -> str:
    """What pressing something with this label does, or "" when the label does not say."""
    low = re.sub(r"^[^a-z0-9]+", "", fold(label))
    low = re.sub(r"^(?:(?:yes|ok|please|confirm|confirm and|i want to)[\s,:-]+)+(?=[a-z])", "", low)
    return next((kind for kind, rx in _LABELS if re.match(rx, low)), "")


def meaning_known(text: str) -> bool:
    """Do the rules for English labels read this already? Then no translation may replace it."""
    return bool(action_class(text)) or bool(re.search(rf"\b{CART}\b", text.lower()))


def stem(word: str) -> str:
    if len(word) > 4 and word.endswith(("sses", "xes", "zes", "ches", "shes")):
        return word[:-2]
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


def tokens(text: str) -> list[str]:
    """Words in any script. Vowel signs, as in Hindi or Tamil, belong to their word."""
    plain = "".join(c if c in "-'" or unicodedata.category(c)[0] in "LNM" else " " for c in fold(text))
    return [w for part in plain.split() if (w := part.strip("-'"))]


def words(text: str) -> list[str]:
    """The words that can name something, without fillers and plural endings."""
    return [stem(w) for w in tokens(text) if w not in _STOP and w not in _NUMBERS]


def number(text: str) -> float:
    """1,299.50 and 1.299,50 and 1 299,50 are the same amount. Three digits after the last mark are thousands."""
    text = re.sub(r"[^\d.,]", "", text).strip(".,")
    at = max(text.rfind("."), text.rfind(","))
    if at < 0 or (len(text) - at - 1 == 3 and text[:at] != "0") or text.count(text[at]) > 1:
        return float(re.sub(r"[.,]", "", text))
    return float(re.sub(r"[.,]", "", text[:at]) + "." + text[at + 1 :])


def _kind(clause: str) -> str:
    low = _FILLER.sub("", clause.lower().strip())
    return next((kind for kind, rx in _ASKS if re.match(rx, low, re.I)), "")


_SAVES = re.compile(r"(?:then |also )*(?:publish|save|submit|post)(?: (?:it|this|that|them|the (?:page|post|article|entry|changes?)|(?:my|the) changes))?$", re.I)


def _split(request: str) -> list[tuple[str, str]]:
    """(kind, words) for each part. A piece that does not start with a verb belongs to the part before it."""
    quotes: list[str] = []

    def hide(m: re.Match) -> str:
        quotes.append(m[0])
        return f"\ue000{len(quotes) - 1}\ue001"

    text = _QUOTED.sub(hide, request.strip())
    parts: list[list[str]] = []
    at = 0
    pieces: list[tuple[str, str]] = []  # (what stood before it, piece)
    gap = ""
    for m in _BREAK.finditer(text):
        pieces.append((gap, text[at : m.start()]))
        gap, at = m[0], m.end()
    pieces.append((gap, text[at:]))
    for before, piece in pieces:
        kind = _kind(piece)
        # "set the price to 5 and stock to 3" is one change, "… and add it to my cart" is another.
        if kind or not parts:
            parts.append([kind, piece])
        else:
            parts[-1][1] += before + piece
            parts[-1][0] = _kind(parts[-1][1]) or parts[-1][0]  # "add the mug, the lamp to my cart"

    def show(text: str) -> str:
        return re.sub("\ue000(\\d+)\ue001", lambda m: quotes[int(m[1])], text).strip(" .,!?")

    whole: list[tuple[str, str]] = []
    for kind, piece in ((kind, show(piece)) for kind, piece in parts):
        if whole and whole[-1][0] in ("create", "edit") and _SAVES.match(piece):
            whole[-1] = (whole[-1][0], f"{whole[-1][1]} and {piece}")  # "... and publish it" is how the change is saved, not a second change
        else:
            whole.append((kind, piece))
    return whole


# "Order the lamp, first name Asha, PIN code 600001": who it is for, not a second thing to order.
_CONTACT = r"(?:(?:first|last|full|family|given|sur) ?name\b|name(?: is|:)|(?:e-?mail|address|city|state|country|phone|mobile)(?: number| address)?(?: is|:)|(?:e-?mail|phone|mobile)(?: number| address)? \S*(?:@|\d{5})|(?:zip|pin|postal|post) ?(?:code)?(?: is|:)? \d)"


def _phrase(kind: str, text: str) -> str:
    """The words between the verb and "to my cart", without a price limit."""
    low = re.sub(r"^\S+\s*", "", _FILLER.sub("", text.lower()))
    low = re.sub(rf"\b(?:to|in|into|on|from|out of|of)\s+(?:my |your |the |our )?(?:shopping )?{CART}\b.*$", "", low)
    low = re.sub(r"\b(?:under|below|less than|up to|at most|within|max(?:imum)?|not more than|cheaper than|for less than)\b.*$", "", low)
    if kind == "order":
        if re.match(r"(?:place|check ?out|pay)\b", _FILLER.sub("", text.lower())):
            return ""  # the order is for whatever is in the cart
        low = re.sub(rf"[\s,;.]+(?:and |with )?(?:my |the )?{_CONTACT}.*$", "", low)
        low = re.sub(r"\b(?:to|at|for delivery|with|using|(?:and )?(?:deliver|ship|send|bring|have (?:it|them))\b)\b.*$", "", low)
    if kind in ("order", "cart_add", "cart_remove"):
        low = re.sub(r"(?<=[^\W\d_]{4})[.!?;]\s.*$", "", low)  # the next sentence says something else
    if kind == "tick":
        low = re.sub(r"\bas (?:not |un)?\w+\b.*$|^off\b|^(?:the |my )?(?:task|to-?do)\b", "", low.strip()).strip()
    if kind in ("delete", "create", "cart_remove", "tick"):
        low = re.sub(r"\b(?:from|to|in|on) (?:my|the|our)\b.*$", "", low)
    if kind in ("cart_add", "cart_remove", "order"):
        low = re.sub(rf"^(?:me )?(?:\d{{1,3}}|{'|'.join(_NUMBERS)}) (?:(?:pieces |units |pcs )?of (?:the )?)?", "", low)
    if kind == "cart_update":
        low = re.sub(r"\b(?:the )?(?:quantity|qty)(?: of)?\b", "", low)
        low = re.sub(r"\bto \S+.*$", "", low)
    if kind == "edit":
        low = re.sub(r"\bto\b.*$|:.*$", "", low)
    return low.strip(" .,!?")


def _quantity(kind: str, text: str) -> int | None:
    low = text.lower()
    m = re.search(r"\b(?:quantity|qty)\b(?:[^\d]*?\bto\b)?[^\d]{0,20}?(\d{1,3})\b", low)
    if not m and kind == "cart_update":
        m = re.search(rf"\bto (\d{{1,3}}|{'|'.join(_NUMBERS)})\b", low)
    if not m and kind in ("cart_add", "order", "cart_remove"):
        m = re.match(rf"\S+\s+(?:me\s+)?(\d{{1,3}}|{'|'.join(_NUMBERS)})\b(?!\s*(?:rs|rupees|%|gb|tb|kg|g|ml|l|cm|mm|inch|\"))", _FILLER.sub("", low))
    if not m:
        return None
    return _NUMBERS.get(m[1]) if m[1] in _NUMBERS else int(m[1])


def everything(task: Task) -> bool:
    """"Empty my cart" names no item because it means all of them."""
    return task.kind == "cart_remove" and (not words(task.phrase)) and not PRONOUN.match(task.phrase) or bool(re.search(r"\b(?:all|every\w*)\b", task.phrase))


def ticked(task: Task) -> str:
    """The state that "mark it as done" asks for."""
    return "not checked" if re.search(r"\bas (?:not |un|incomplete|open)|\bun(?:tick|check)", task.text.lower()) else "checked"


def _limit(text: str) -> float | None:
    m = re.search(rf"\b(?:under|below|less than|up to|at most|within|max(?:imum)?(?: price)?|not more than|cheaper than)\s*(?:of\s*)?{MARK}?\s*({AMOUNT})", text.lower())
    return number(m[1]) if m else None


def _is_college(request: str) -> bool:
    low = request.lower()
    if re.search(rf"\b(?:{CART}|items?|products?|check ?out|shop|website|buy|price|order|wish ?list)\b", low):
        return bool(re.search(r"\b[A-Za-z]{2,4}-\d{3}[A-Za-z]?\b|\belectives?\b", request))
    return bool(
        re.search(r"\b[A-Z]{2,4}[ -]?\d{3}[A-Z]?\b|\b[a-z]{2,4}-\d{3}\b", request)
        or re.search(r"\b(?:courses?|electives?|semesters?|tuition|hall ?tickets?|admit cards?|timetable|registrar|transfer|enrol\w*|my dues|college fees?|exam fees?|download)\b", low)
        or re.search(r"\b(?:apply|submit|send|request)\b.*\bleave\b|\bleave (?:from|on|for|application)\b|\bpay\b.*\bfees?\b", low)
    )


def plan(request: str) -> Goal | None:
    """The goal for a request about an ordinary website, or None when it is about a college portal."""
    if _is_college(request):
        return None
    tasks: list[Task] = []
    context = ""  # "find the cheapest kettle and add it to my cart": what "it" is
    found = _split(request)
    changes = any(k not in ("", "read", "find") for k, _ in found)
    for kind, text in found:
        if not text:
            continue
        if kind in ("", "find") and changes:
            context = text
            continue
        if kind in ("", "find", "read"):
            tasks.append(Task(kind="read", text=text, known=bool(kind)))
            context = text
            continue
        phrase = _phrase(kind, text)
        low = text.lower()
        source = f"{context} {low}" if PRONOUN.match(phrase) else low
        pick = "cheapest" if re.search(r"\b(?:cheapest|lowest[- ]priced?|least expensive|lowest price)\b", source.lower()) else "dearest" if re.search(r"\b(?:most expensive|dearest|priciest|costliest|highest[- ]priced?)\b", source.lower()) else ""
        if PRONOUN.match(phrase) and context and not tasks_named(tasks):
            phrase = _phrase("order", context)
        if kind in ("cart_add", "cart_remove", "order") and " and " in phrase or "," in phrase:
            phrase = f"{_quantity(kind, text) or ''} {phrase}".strip()  # each of several items has its own number
        parts = [p for p in re.split(r"\s*,\s*(?:and\s+)?|\s+and\s+", phrase) if p] if kind in ("cart_add", "cart_remove", "delete", "order") and not _QUOTED.search(text) else [phrase]
        for part in parts or [""]:
            amount = _quantity(kind, f"add {part}") if len(parts) > 1 else _quantity(kind, text)
            if len(parts) > 1:
                part = re.sub(rf"^(?:\d{{1,3}}|{'|'.join(_NUMBERS)}) ", "", part)
            tasks.append(Task(kind="cart_add" if kind == "order" and len(parts) > 1 else kind, text=text, phrase=part, whole=phrase if len(parts) > 1 else "", quantity=amount, limit=_limit(source), pick=pick))
        if kind == "order" and len(parts) > 1:  # several things are one order: first the cart, then the checkout
            tasks.append(Task(kind="order", text=text, limit=None))
    if not tasks:
        tasks = [Task(kind="read", text=request)]
    return Goal(kind="site", objective=request, tasks=tasks, dates=domain.find_dates(request), max_steps=40, postconditions=[f"{t.kind}_recorded" if t.kind != "read" else "answer_supported" for t in tasks])


VAGUE = re.compile(r"\b(?:something|anything|some ?thing|stuff|whatever|a gift|a present|need|want|looking for|useful for)\b", re.I)


def loose(task: Task) -> bool:
    """Does it describe what the thing is for instead of naming it? "Something to boil water" matches no name on a site."""
    return task.kind in ("cart_add", "order", "read") and bool(VAGUE.search(task.phrase or (task.text if task.kind == "read" else "")))


def tasks_named(tasks: list[Task]) -> bool:
    """Is there an earlier part that acts on something, so that "it" can mean that?"""
    return any(t.kind != "read" for t in tasks)


def facts_given(task: Task) -> list[str]:
    """Numbers and quoted words that the user gave for a form."""
    quoted = [next(g for g in m.groups() if g) for m in _QUOTED.finditer(task.text)]
    rest = _QUOTED.sub(" ", task.text)
    mails = re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", rest)
    return quoted + mails + re.findall(r"(?<![\w.-])\d[\d,]*(?:\.\d+)?(?![\w-])", rest)
