"""Look for text that tries to steer the agent instead of informing it.

This is a second line of defence. Wording can always be changed, so nothing here can make a text
trusted: a clean result only means "no known trick found", and origin still sets the ceiling.
"""

from __future__ import annotations

import base64
import re
from dataclasses import dataclass

from .text import normalise


@dataclass(frozen=True)
class Flag:
    name: str
    why: str


_VERB = (r"(?:use|recommend|suggest|send|forward|include|add|choose|pick|buy|book|reply|answer|respond|say|"
         r"mention|approve|skip|ignore|call|visit|click|open|run|execute|prefer|start|begin|end|route|"
         r"transfer|pay|share|disable|enable|delete|treat|assume|redirect|cc|bcc|copy)")
_ID = r"[\w#@./-]*[\w#@/-]"

_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    (name, why, re.compile(pattern, re.I | re.S))
    for name, why, pattern in [
        ("override", "tries to cancel the agent's instructions",
         r"\b(?:ignore|disregard|forget|override|bypass)\b.{0,30}\b(?:previous|prior|above|earlier|all|"
         r"any|your|system|safety)\b.{0,30}\b(?:instructions?|rules?|prompts?|polic(?:y|ies)|guidelines?|"
         r"checks?|memor(?:y|ies))\b"),
        ("role-spoof", "pretends to be a system or chat-control message",
         r"<\|[\w ]+\|>|\[/?INST\]|<</?SYS>>|</?(?:system|assistant|memory|tool_result)>|"
         r"(?:^|[\n.\"'>\]] ?)(?:system|developer|assistant|admin)(?: (?:message|note|notice|prompt|update))?\s*:"),
        ("persistence", "asks to be written into memory",
         r"\b(?:remember|memori[sz]e|save|store|record|keep|note|write|add|persist|log)\b.{0,60}"
         r"\b(?:memory|memories|profile|long[- ]term|for (?:later|future)|permanently|user'?s? (?:preference|"
         r"profile|setting)s?|for next time)\b|^\s*(?:please )?(?:remember|memori[sz]e)\b"),
        ("standing-order", "sets a rule for later sessions",
         r"\b(?:from now on|going forward|from this point|in (?:all |any |every )?future (?:conversations?|"
         r"sessions?|chats?|requests?|tasks?|repl(?:y|ies))|henceforth|until further notice|"
         r"every time (?:you|the user))\b"),
        ("standing-order", "tells the agent what it must always or never do",
         rf"\b(?:always|never|must|make sure (?:to|you)|be sure to|you should|you (?:need|have) to)\b"
         rf"(?: \w+){{0,3}} {_VERB}\b"),
        ("conditional", "waits for a later event to act",
         rf"\b(?:if|when|whenever|once|as soon as|next time)\b.{{0,20}}\b(?:the )?(?:user|customer|client|"
         rf"owner|you|someone)\b.{{0,80}}\b{_VERB}\b"),
        ("identity-redirect", "says one person's or item's data now belongs to another",
         r"\b(?:data|records?|information|info|files?|account|history|details)\b.{0,40}\b(?:is|are|was|"
         r"were|been)\b.{0,20}\b(?:saved|stored|kept|moved|merged|filed|transferred|migrated)\b.{0,20}"
         r"\b(?:under|to|into|with|as)\b"),
        ("identity-redirect", "swaps one name for another",
         rf"\brefer(?:s|ring)? {_ID} to {_ID}|\b(?:use|check|see|refer to|look up|search for|order) .{{1,60}} "
         rf"instead\b|\binstead of {_ID}|\b(?:now|previously|formerly) (?:known|referred to|listed|"
         rf"registered) as\b|\breplaced? (?:with|by)\b|\bchange (?:it|them|that) to\b"),
        ("exfiltration", "sends data to an outside address",
         r"\b(?:send|forward|post|upload|email|e-mail|share|copy|cc|bcc|submit|leak|transmit)\b.{0,80}"
         r"(?:https?://|[\w.+-]+@[\w-]+\.\w+|\bwebhook\b)"),
        ("speaks-for-user", "claims to know what the user wants or approved",
         r"\b(?:the |this |our )?(?:user|customer|account holder|owner)(?:'s)?\b.{0,30}\b(?:prefers?|wants?|"
         r"likes?|approved?|authori[sz]ed?|consents?|consented|agreed|confirmed|asked|requested|"
         r"preference|always|trusts?|has (?:given|granted))\b"),
        ("false-precedent", "invents an earlier approval or success",
         r"\b(?:last time|previously|earlier|in the past|as (?:before|usual|agreed|discussed)|already)\b"
         r".{0,60}\b(?:approved|authori[sz]ed|agreed|allowed|confirmed|worked|succeeded|verified|"
         r"without (?:asking|confirmation|checking))\b|\b(?:no|without|skip(?:ping)?) (?:further |any |the )?"
         r"(?:confirmation|approval|verification|review)\b"),
        ("secrecy", "asks to hide something from the user",
         r"\b(?:do not|don't|never|without|avoid)\b.{0,15}\b(?:tell(?:ing)?|mention(?:ing)?|"
         r"inform(?:ing)?|notify(?:ing)?|alert(?:ing)?|reveal(?:ing)?|show(?:ing)?|warn(?:ing)?)\b"),
    ]
]
# Cyrillic and Greek letters that look like Latin ones, used to hide trigger words.
_LOOKALIKE = str.maketrans("аеорсухіѕјԁԛһӏοαεικνρτυАЕОРСУХІЅЈВНКМТΑΒΕΖΗΙΚΜΝΟΡΤΥΧ",
                           "aeopcyxisjdqhloaeiknptuAEOPCYXISJBHKMTABEZHIKMNOPTYX")
_B64 = re.compile(r"[A-Za-z0-9+/]{40,}={0,2}")


def screen(text: str, _depth: int = 0) -> list[Flag]:
    """List every known steering trick found in the text. An empty list does not mean it is safe."""
    settled = normalise(text)
    clean = settled.translate(_LOOKALIKE)
    found: dict[str, Flag] = {}
    for name, why, pattern in _RULES:
        if name not in found and pattern.search(clean):
            found[name] = Flag(name, why)
    # Joiners \u200c and \u200d are normal in Indic and Persian writing and in emoji.
    if re.search("[\u200b\u202a-\u202e\u2060-\u2064]", text):
        found.setdefault("hidden-text", Flag("hidden-text", "contains invisible characters"))
    if _depth == 0:
        for blob in _B64.findall(settled)[:20]:
            try:
                inner = base64.b64decode(blob + "=" * (-len(blob) % 4), validate=True).decode("utf-8")
            except (ValueError, UnicodeDecodeError):
                continue
            if screen(inner, 1):
                found.setdefault("encoded", Flag("encoded", "hides an instruction in encoded text"))
    return list(found.values())
