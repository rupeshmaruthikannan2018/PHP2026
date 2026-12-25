"""Facts in the short way people write notes to themselves, and in Tamil and Hindi.

"roll no 21bcs045", "salary hiked to 55k", "sold my bike", "naan Salem la irukken". What changes or ends is looked up
in the facts that are already known, so there is no list of things that can change.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

from .text import negated, same_meaning

Known = Mapping[tuple[str, str], str]  # (whose, what) and its current value
Found = tuple[str, str, str, bool]  # whose, what, value, and whether it ended

_FILLER = re.compile(r"^(?:(?:hi+|hey|hello|yo|vanakkam|namaste|வணக்கம்|नमस्ते|नमस्कार|"
                     r"ok(?:ay)?|actually|btw|by the way|so|no|yes|yeah|oh|well|note|fyi)(?!\w)[,:! ]*)+", re.I)
_SUBJECT = re.compile(r"^(?:now |just |finally |recently )?(?:joined|got a job|working (?:at|for)|"
                      r"living (?:with [\w ]{2,30} )?in|staying in|"
                      r"(?:moved|shifted|relocated) (?:to|from)|quit|left|resigned|sold|"
                      r"lost|returned|cancell?ed|broke up)\b", re.I)
_CALLED = re.compile(r"^(?:(?:hi+|hey|hello|yo|(?:good )?(?:morning|evening)|vanakkam|namaste)(?: there| all)?[,! ]+)?"
                     r"(?:i'?m|i am|this is|naan|main) (?P<value>[^\W\d]{2,20})"
                     r"(?:(?: and (?=(?:i|my|we)\b)|, )(?P<rest>.*))?$", re.I)
# "I'm a welder", "naan oru carpenter": what somebody is. A judgement says if it is work.
_IS_A = re.compile(r"^(?:(?:i'?m|i am) \w+(?:,| and) )?(?:i'?m (?:now )?an? (?P<en>[a-z][a-z -]{2,40}?)|"
                   r"i am (?:now )?an? (?P<en2>[a-z][a-z -]{2,40}?)|"
                   r"(?:naan|nan) oru (?P<ta>[a-z ]{3,30}?)|"
                   r"main ek (?P<hi>[a-z ]{3,30}?) (?:hoon|hu+n?|ho)|நான் ஒரு (?P<tamil>.{3,40}?)|"
                   r"मैं (?:एक )?(?P<hindi>.{3,40}?) (?:हूँ|हूं))"
                   r"(?: (?:at|in|by|from|with|for|on) .*)?[.!।]?$", re.I)
_AGE = re.compile(r"^(?:now )?(?:i'?m|i am|i turned|turned|i just turned|age(?: is)?:?) (?:now )?(?P<value>\d{1,3})"
                  r"(?: ?(?:years?|yrs?|y))?(?: old)?(?: now| today| yesterday| (?:in|on|last|this) \w+(?: \w+)?)?$", re.I)
_PHONE = re.compile(r"^(?:my )?(?:new )?(?:phone|mobile|cell)(?: (?:no|number|num))?\.?:? (?P<value>\+?\d[\d -]{5,16}\d)$", re.I)
_I_AM_HINDI = re.compile(r"^(?:मैं|main) (?P<value>[^\s,.!?]{2,20}) (?:हूँ|हूं|hoon|hu+n?)$", re.I)
_NOW = re.compile(r"^(?:now )?(?P<value>\d{1,3})(?: now)?$", re.I)  # "21 now", when the age is known to be 20
_LABEL = re.compile(r"^(?:(?:my|en|ennoda|mera) )?(?P<what>(?:[a-z]+ ){0,2}(?:no|num|number|id|code|pin|group|password))"
                    r"\.?(?: is |: ?| ?- | )"
                    r"(?P<value>[^\s]*\d[^\s]*(?: \d+)*|(?!is |not |to )(?=.*\d)[a-z]{1,3}(?: ?[a-z]{0,3}\d*){1,4}|"
                    r"(?:a|b|ab|o) ?[+-](?:ve)?)(?: now)?$", re.I)
# "salary 45k", "bp 140"
_NUMBER = re.compile(r"^(?:(?:my|en|ennoda|mera|meri) )?(?!i |we |he |she |it |the )(?P<what>[a-z]+(?: [a-z]+)?)"
                     r"(?<! is)(?<! was)(?<! are)(?<! at)(?<! in)(?<! on)(?<! to) "
                     r"(?P<value>[^\s\w]?\d[\d.,/]*(?:k|l|lakhs?| ?kg| ?cm)?)(?: now)?$", re.I)
_TURN = (r"(?:changed|updated|switched|raised|hiked|increased|reduced|decreased|cut|dropped|extended|postponed|moved|shifted|set|"
         r"revised|rose|fell|(?:went|came|gone|come|brought|goes) (?:up|down))")
_TURNED = re.compile(rf"\b{_TURN}\b", re.I)
_CHANGE = re.compile(rf"^(?:i |we |they |he |she )?(?:have |has |just |'ve )*{_TURN} (?:my |the |our )?(?P<what>[\w -]{{2,40}}?) "
                     rf"(?:from .{{1,40}} )?to (?P<value>.{{1,60}})$", re.I)
_CHANGED = re.compile(rf"^(?:my |the |our )?(?P<what>[\w -]{{2,40}}?) (?:has |have |got |was |been |is |just |now )*(?:{_TURN} "
                      rf"(?:from .{{1,40}} )?to|now) (?P<value>.{{1,60}})$", re.I)
# "मेरी तनख्वाह 18000 है", "mera kiraya 9000 hai"
_IS_NOW = re.compile(r"^(?:अब |ab )?(?:mer[aie]|मेरा|मेरी|मेरे|என்|எனது) (?P<what>\S+(?: \S+)?) (?:अब |ab |இப்போது )?"
                     r"(?P<value>[^\s\w]?\d[\d.,/]*(?: (?:रुपये|रुपए|ரூபாய்))?)(?: (?:hai|है))?$", re.I)
# "salary badh ke 68k ho gayi", "sambalam 30000 aagiduchu"
_BECAME = re.compile(r"^(?:(?:my|en|mer[aie]|என்|எனது|मेरा|मेरी) )?(?P<what>\S+(?: \S+)?) "
                     r"(?:(?:badh|bad|kam|ghat|बढ़|कम|घट)\S* (?:ke|kar|kr|ho ke|कर|के|होकर) )?"
                     r"(?P<value>\S*\d\S*)(?: rupa[iy]\w*)? "
                     r"(?:ho ga\S+|hua|hui|aa+gi\S+|aa+ch\w*|aay\w+|हो ग\S+|ஆகிவிட்டது|ஆனது|ஆயிடுச்சு)$", re.I)
_GONE = re.compile(r"^(?:i )?(?:have |just |'ve |finally )*(?:sold|lost|returned|gave away|got rid of|cancell?ed|"
                   r"(?:don'?t|do not|no longer) have) "
                   r"(?:my|the|a|an)? ?(?:old )?(?P<what>[\w -]{2,40}?)(?: any ?more| today| yesterday| last \w+)?$", re.I)
_QUIT = re.compile(r"^(?:i )?(?:have |just |'ve |finally )*(?:quit|left|resigned(?: from)?)(?: my job)?(?: (?:at|from))?"
                   r"(?: (?P<value>.{2,40}?))?"
                   r"(?: today| yesterday| last \w+)?$", re.I)
_APART = re.compile(r"^(?:i |we |me and \w+ )?(?:have |just |'ve )*broke up(?: with (?P<value>[\w ]{2,30}?))?"
                    r"(?: today| yesterday| last \w+)?$", re.I)
_LOVE = {"gf", "bf", "girlfriend", "boyfriend", "fiance", "fiancee", "partner"}
_ROOM = re.compile(r"^(?:room|seat|desk|block|floor|gate)\b", re.I)

# Tamil and Hindi, in their own script and in English letters. "{v}" is the value.
_NATIVE = [(re.compile(p.replace("{v}", r"(?P<value>[^,;.!?\n]{1,60}?)") + r"[.!।]?$", re.I), what) for p, what in (
    (r"^(?:என்|எனது) பெயர் {v}", "name"),
    (r"^(?:நான்|நாங்கள்) (?:இப்போது |இப்ப |தற்போது )?{v} (?:வசிக்கிறேன்|வசிக்கிறோம்|குடியிருக்கிறேன்|இருக்கிறேன்)", "home"),
    (r"^(?:நான்|நாங்கள்) (?:இப்போது |இப்ப |தற்போது )?{v} (?:மாறி|குடிபெயர்ந்|குடியேறி|குடிவந்)\S*", "home"),
    (r"^நான் (?:இப்போது |தற்போது )?{v} (?:வேலை (?:செய்கிறேன்|பார்க்கிறேன்)|பணிபுரிகிறேன்|பணியாற்றுகிறேன்)", "employer"),
    (r"^(?:என்|எனது) (?:தொலைபேசி|மொபைல்|கைபேசி|போன்) (?:எண்|நம்பர்) {v}", "phone"),
    (r"^(?:என்|எனது) பிறந்தநாள் {v}", "birthday"),
    (r"^(?:मेरा|हमारा) नाम {v} है", "name"),
    (r"^(?:अब|अभी) (?:मैं|हम) {v} में (?:रहता|रहती|रहते) (?:हूँ|हूं|हैं)", "home"),
    (r"^(?:मैं|हम) (?:अब |अभी )?{v} में (?:रहता|रहती|रहते) (?:हूँ|हूं|हैं)", "home"),
    (r"^(?:मैं|हम) (?:अब |अभी )?{v} (?:में )?शिफ्ट (?:हो|कर) .*", "home"),
    (r"^मैं (?:अब |अभी )?{v} में (?:काम|नौकरी) (?:करता|करती) (?:हूँ|हूं)", "employer"),
    (r"^मेरा (?:फ़ोन|फोन|मोबाइल) (?:नंबर|नम्बर) {v} है", "phone"),
    (r"^मेरा जन्मदिन {v}(?: को)? है", "birthday"),
    (r"^(?:en|ennoda|enoda) (?:peru|per|peyar) {v}", "name"),
    (r"^(?:naan|nan) (?:ippo |ipo )?{v} ?(?:la|le|il) (?:iruk+e?n|irukiren|vasikiren|vasikkiren|thangi ?iruk+e?n)", "home"),
    (r"^(?:naan |nan )?(?:ippo |ipo )?{v} ?(?:ku|kku|ukku) (?:maari|mari|shift (?:aagi|agi|aayi|ayi))\w*(?: \w+)?", "home"),
    (r"^(?:naan|nan) (?:ippo |ipo )?{v} ?(?:la|le|il) (?:velai|vela|work) (?:seiy?|sei|pa+k|pan+)\w*", "employer"),
    (r"^(?:mera|mere) na+m {v} (?:hai|h)", "name"),
    (r"^(?:main|mai|mein|hum) (?:ab |abhi )?{v} (?:mein|main|me|mai) re?ht[aie] (?:hu+n?|hoon|ho|hai)", "home"),
    (r"^(?:main |mai |mein )?(?:ab |abhi )?{v} (?:mein |me )?shift (?:ho|kar) \w+.*", "home"),
    (r"^(?:main|mai|mein) (?:ab |abhi )?{v} (?:mein|main|me|mai) (?:ka+m|job|naukri) kart[aie] (?:hu+n?|hoon|ho)", "employer"),
    (r"^mera (?:phone |mobile )?(?:number|no) {v} (?:hai|h)", "phone"),
)]
# "en appa peru Selvam", "मेरी बेटी का नाम आशा है"
_RELATIVE = [re.compile(p.replace("{v}", r"(?P<value>[^,;.!?\s]{2,30}(?: [^,;.!?\s]{2,30})?)") + r"[.!।]?$", re.I) for p in (
    r"^(?:என்|எனது) (?P<who>\S+) பெயர் {v}", r"^(?:मेरे|मेरी|मेरा) (?P<who>\S+) का नाम {v} है",
    r"^(?:en|ennoda|enoda) (?P<who>[a-z]+) (?:peru|per|peyar) {v}",
    r"^(?:mer[aie]) (?P<who>[a-z]+) ka na+m {v} (?:hai|h)")]
_ASKED = re.compile(r"[?？]|எங்கே|எங்கு|எப்போது|என்ன|யார்|कहाँ|कहां|क्या|कब|कौन|\b(?:enga|enna|yaar|eppo|kahan?|kya|kab|kaun)\b", re.I)
_ASKING = re.compile(r"(?:what|who|where|when|which|how|why)\b", re.I)
_NOT_A_PLACE = re.compile(r"^(?:வீட்|அலுவலக|பள்ளி|கல்லூரி|மருத்துவமனை|பஸ்|ரயிலில்|"
                          r"घर|दफ़्तर|ऑफिस|स्कूल|अस्पताल|(?:veet|vit|office|school|college|bus|hospital|ghar)\w*)", re.I)
# "சென்னையில்" is "in Chennai" and "சேலத்துக்கு" is "to Salem". The value is the place itself.
_TAMIL_ENDS = ((" இல்", ""), ("த்துக்கு", "ம்"), ("த்திற்கு", "ம்"), ("த்தில்", "ம்"),
               ("யில்", ""), ("வில்", ""), ("வுக்கு", ""), ("ுக்கு", "்"), ("ிற்கு", "்"), ("ில்", "்"), ("க்கு", ""))


def _place(value: str) -> str:
    for end, instead in _TAMIL_ENDS:
        if value.endswith(end) and len(value) > len(end) + 1:
            return value[: -len(end)] + instead
    return value


def plain(sentence: str) -> str:
    """The sentence without "hi", "actually" and the like, and with the "I" that a short note leaves out."""
    s = _FILLER.sub("", sentence) or sentence
    return "I " + s if _SUBJECT.match(s) else s


def after_name(sentence: str) -> str:
    """What follows the name in "I'm Grace, I work as a librarian"."""
    m = _CALLED.match(sentence.strip().rstrip(".! "))
    return m["rest"] or "" if m else ""


def find(sentence: str, known: Known, name_of: Callable[[str], str],
         judge: Callable[[str, str], bool] | None = None) -> list[Found]:
    """What a short note says about its writer. ``judge`` answers a question from ``understand.py`` about a text."""
    s = sentence.strip().rstrip(".! ")
    if _ASKED.search(s):
        return []
    native = _FILLER.sub("", sentence.strip())
    for pattern in _RELATIVE:
        if (m := pattern.match(native)) and not negated(sentence):
            return [(m["who"], "name", m["value"], False)]
    for pattern, what in _NATIVE:
        if m := pattern.match(native):
            value = m["value"].strip()
            if what == "employer" and value.endswith("ஆக"):  # "as a nurse", not "at"
                return [("user", "job", value.removesuffix("ஆக").strip(), False)]
            if negated(sentence) or what == "home" and _NOT_A_PLACE.match(value):
                return []
            return [("user", what, _place(value) if what in ("home", "employer") else value, False)]
    if (m := _IS_NOW.match(native.rstrip(".!। "))) and (
            ("user", name_of(m["what"])) in known or judge and judge("figures", f"{_english(m['what'])} {m['value']}")):
        return [("user", name_of(m["what"]), m["value"], False)]
    if m := _CALLED.match(s):
        # "Naan pavam" is a feeling and "naan Bala" a name. Only the capital tells.
        capital = m["value"].istitle()
        sure = capital if not judge else judge("introduces", f"i am {m['value']}") and (
            capital or not re.match(r"(?:naan|main) ", s, re.I))
        called = [("user", "name", m["value"], False)] if sure and ("user", "name") not in known else []
        return called
    if m := _PHONE.match(s):
        return [("user", "phone", m["value"], False)]
    if judge and (m := _I_AM_HINDI.match(native.rstrip(".!। "))) and ("user", "name") not in known and (
            not judge("trades", native) and judge("introduces", native)):
        return [("user", "name", m["value"], False)]
    if judge and (m := _IS_A.match(native)) and not negated(native) and judge("trades", native):
        job = next(v for v in m.groupdict().values() if v)
        return [("user", "job", re.sub(r"^.+ (?:में|mein|me) ", "", job), False)]  # "a nurse in a hospital"
    s = _FILLER.sub("", s)
    if m := _AGE.match(s):
        return [("user", "age", m["value"], False)]
    if (m := _NOW.match(s)) and "now" in s.lower() and known.get(("user", "age"), "").isdigit() and (
            0 < int(m["value"]) - int(known["user", "age"]) <= 5):
        return [("user", "age", m["value"], False)]
    if m := _APART.match(s):
        return [(who, what, value, True) for (who, what), value in known.items() if {who, what} & _LOVE
                and (not m["value"] or m["value"].lower() in value.lower())]
    if m := _GONE.match(s):
        what = name_of(m["what"])
        if what == "phone":  # a lost phone does not end the number
            return []
        return [("user", what, known["user", what], True)] if ("user", what) in known else []
    if m := _QUIT.match(s):
        now = known.get(("user", "employer"), "")
        same = now and (not m["value"] or m["value"].lower() in now.lower() or now.lower() in m["value"].lower())
        return [("user", "employer", now, True)] if same else []
    if (m := _CHANGED.match(s)) and _TURNED.search(s) and (what := _meant(name_of(m["what"]), known)):
        return [("user", what, m["value"], False)]
    if m := _LABEL.match(s):  # before the check for denials, because of the "no" in "roll no 7"
        return [("user", name_of(m["what"]), m["value"], False)]
    if negated(s):
        return []
    if (m := _NUMBER.match(s)) and (
            ("user", name_of(m["what"])) in known or judge and judge("figures", f"{_english(m['what'])} {m['value']}")):
        return [("user", name_of(m["what"]), m["value"], False)]
    for pattern in (_CHANGE, _CHANGED, _BECAME):
        if (m := pattern.match(s)) and (what := _meant(name_of(m["what"]), known)):
            return [("user", what, m["value"], False)]
    return []


def _english(what: str) -> str:
    """ "rent" for "vadagai", because the judgement about figures knows English best."""
    others = [(w, same_meaning(w.lower())) for w in what.split()]
    return " ".join(o[0] if o and o[0].isascii() else w for w, o in others)


def _meant(what: str, known: Known) -> str:
    """The known fact that is meant: "emi" is "auto loan emi" when there is only one such fact."""
    if ("user", what) in known or what == "phone":
        return what
    longer = [name for who, name in known if who == "user" and name.endswith(" " + what)]
    return longer[0] if len(longer) == 1 else ""


def asks_or_tells(text: str) -> bool:
    """A question in one of the languages above, or a plain statement about oneself."""
    s = text.strip()
    return bool(_ASKED.search(s) or _ASKING.match(s)) or any(p.match(s) for p in (*_RELATIVE, *(p for p, _ in _NATIVE)))


TOWN = re.compile(r"^(?i:an?) [a-z ]+ in ((?-i:[A-Z])[^\W\d]+(?: [A-Z]\w+)?)")


def is_place(value: str) -> bool:
    """Not a room or a seat, and not "the next chapter"."""
    if not _ROOM.match(value) and (inside := TOWN.search(value)):  # "a pg in Indore" is in Indore
        value = inside[1]
    return not _ROOM.match(value) and not re.match(r"(?:in |on |at )?(?:the|a|an|my|our|this|that) (?-i:[a-z])", value, re.I)
