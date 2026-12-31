"""Pull simple facts out of a sentence, and check facts that a model proposes.

The rules are narrow on purpose. A missed fact is still found in the raw text; a wrong fact would
replace a right one.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from . import shorthand
from .reading import SLOTS, Reading
from .text import HEDGES, anchors, containment, content_tokens, is_relative, negated, normalise, sentences, words
from .timeparse import MONTHS


@dataclass(frozen=True)
class Fact:
    entity: str
    attribute: str
    value: str
    text: str
    multi: bool = False  # several values can be true at once, such as allergies
    ends: bool = False  # the sentence says the value stopped being true
    sure: float = 1.0  # the learned reader is not always; see SURE


# Nouns whose value changes and has one current answer. "My dog is asleep" must not become a fact.
_PLAIN = ("password|passcode|pin|address|email|phone|number|mobile|deadline|date|birthday|price|budget|limit|"
          "version|port|url|link|website|time|room|status|city|hometown|country|job|title|role|salary|size|"
          "height|weight|diet|language|timezone|username|nickname|plan|model|colou?r|location|venue|seat|"
          "hotel|airline|bank|insurance|gate|flight|goal|major|blood type|account|code|id|schedule|dose|"
          "medication|threshold|policy|region|branch|endpoint|database|framework")
_PERSON = ("name|wife|husband|partner|girlfriend|boyfriend|fiancee?|boss|manager|doctor|dentist|therapist|teacher|"
           "coach|lawyer|landlord|lead|owner|contact|assistant|mentor|roommate|surname|company|employer|school|"
           "university|team|car|phone model")
_ATTR = rf"(?:(?:[\w-]+ ){{0,3}}?(?:{_PLAIN}|{_PERSON}))"
_IS = r"(?:is|are|'s|has (?:been )?changed to|(?:has )?changed to|is changed to|was changed to|has moved to|will be)"
_VALUE = r"(?P<value>[^\n]{1,120})"
_ADV = r"(?:now |currently |actually |officially |just |finally |recently |still )*"

_PATTERNS: list[tuple[re.Pattern[str], str, bool]] = [
    (re.compile(p, re.I), a, multi)
    for p, a, multi in [
        (rf"\b(?:my name(?: is|'s)|call me) {_VALUE}", "name", False),
        (rf"\b(?:I|we)(?:'m| am|'re| are)? {_ADV}"
         rf"(?:live|living|reside|based|stay|staying|settled) (?:with [\w ]{{2,30}} )?in {_VALUE}",
         "home", False),
        (rf"\b(?:I|we)(?:'ve| have)? {_ADV}(?:moved|relocated|shifted|migrated) (?:back )?(?:from [\w ]{{1,30}} )?to {_VALUE}",
         "home", False),
        (rf"\bI(?:'m| am)? {_ADV}(?:work|working|employed) (?:at|for) {_VALUE}", "employer", False),
        (rf"\bI(?:'ve| have)? {_ADV}(?:joined|started (?:working )?at|got a job at) {_VALUE}", "employer", False),
        (rf"\bI {_ADV}work as (?:an? )?{_VALUE}", "job", False),
        (rf"(?:\bI(?:'m| am) |^){_ADV}allergic to {_VALUE}", "allergy", True),
        (rf"\bI(?:'m| am) {_ADV}(?P<value>(?:a )?(?:vegan|vegetarian|pescatarian)\b)", "diet", False),
        (rf"\bI own an? {_VALUE}", "owns", True),
    ]
]
_NAME = r"(?:[A-Z][\w-]+(?: [A-Z][\w-]+){0,2})"
_MY = re.compile(rf"\bmy (?:new |current |updated )?(?P<attr>favou?rite [\w ]{{2,25}}?|{_ATTR}) {_IS} {_ADV}{_VALUE}", re.I)
# Any "my X is Y". Too loose by itself: a learned judgement must say that the sentence is a lasting fact.
_MY_ANY = re.compile(rf"^(?:and |but |also,? )?(?:my|our) (?:new |current |updated )?"
                     rf"(?P<attr>[\w][\w ]{{1,30}}?) {_IS} {_ADV}{_VALUE}", re.I)
_NAMED = re.compile(rf"\b(?P<entity>{_NAME})'s (?i:(?:new |current |updated )?(?P<attr>favou?rite [\w ]{{2,25}}?|{_ATTR})"
                    rf" {_IS} {_ADV}{_VALUE})")
_NAMED_VERB = re.compile(rf"\b(?P<entity>{_NAME}) (?i:{_ADV}(?P<verb>lives in|moved to|works at|works for|joined) {_VALUE})")
# "My sister's name is Priya", "mom's birthday is June 4": the person is whoever the word names.
_KIN = re.compile(rf"(?:\b(?:my|our) |^)(?!(?:my|our|the|a|an|your|his|her|their) )(?P<entity>[a-z]+(?: [a-z]+)?)'s "
                  rf"(?:new |current |updated )?(?P<attr>favou?rite [\w ]{{2,25}}?|{_ATTR}) {_IS} {_ADV}{_VALUE}", re.I)
# "wife name is Kala"
_KIN_NAME = re.compile(r"^(?:my |our )?(?P<entity>(?:(?:elder|younger|big|little|best) )?"
                       r"(?:wife|husband|son|daughter|mother|father|mom|mum|dad|amma|appa|sis|bro|"
                       r"brother|sister|friend|gf|bf|girlfriend|boyfriend|uncle|aunt|cousin|baby|dog|cat)) (?P<attr>name) "
                       r"(?:is )?(?P<value>[^\W\d]{2,20}(?: [^\W\d]{1,20})?)$", re.I)
# "my mother moved to Karur"
_KIN_PLACE = re.compile(rf"^(?:my |our )?(?P<entity>(?:(?:elder|younger|big|little) )?[a-z]+) {_ADV}(?P<verb>is in|lives in|"
                        rf"stays in|moved to|shifted to|works at|works for|joined) (?P<value>(?-i:[A-Z])[^\n]{{1,60}})", re.I)
_NOBODY = re.compile(r"(?:let|it|that|what|here|there|he|she|who|where|when|how|today|this|one)\b", re.I)  # "let's", "what's"
# "wifi password is tiger123"
_BARE = re.compile(rf"^(?!(?:the|my|our|your|his|her|their|this|that|a|an|what|which|if|when) )(?P<attr>{_ATTR}) is "
                   rf"{_ADV}{_VALUE}", re.I)
# "shop rent is 12000": with a number it can be about anything
_BARE_ANY = re.compile(r"^(?!(?:the|my|our|your|his|her|their|this|that|a|an|what|which|if|when|it|he|she|there|here|today) )"
                       r"(?P<attr>[a-z]+(?: [a-z]+){0,2}) is (?P<value>[^\s\d]{0,4}\d[\w.,/-]*(?: \w+)?)$", re.I)
# "My blood pressure is 150" says enough: a figure for something of one's own.
_FIGURE = re.compile(r"[^\s\w]?\d[\d.,/]*(?:k|l)?[.!]?$", re.I)
_THE = re.compile(rf"\bthe (?:new |current |updated )?(?P<attr>{_ATTR})"
                  rf"(?: (?:for|of) (?P<of>[\w' -]{{2,40}}?))? {_IS} {_ADV}{_VALUE}", re.I)
_ENDS = [
    (re.compile(rf"\bI (?:no longer|don'?t|do not) (?:live|reside|stay) in {_VALUE}", re.I), "home"),
    (re.compile(rf"\bI (?:no longer|don'?t|do not) work (?:at|for) {_VALUE}", re.I), "employer"),
    (re.compile(rf"\bI(?:'m| am) (?:no longer|not) (?:living|staying) in {_VALUE}", re.I), "home"),
    (re.compile(rf"\bI(?:'m| am) (?:no longer|not) working (?:at|for|in) {_VALUE}", re.I), "employer"),
    (re.compile(rf"\bI (?:quit|left) (?:my job at )?(?=[A-Z]){_VALUE}"), "employer"),
    (re.compile(rf"\bI(?:'m| am) (?:no longer|not) allergic to {_VALUE}", re.I), "allergy"),
]
_VERBS = {"lives in": "home", "moved to": "home", "works at": "employer", "works for": "employer",
          "joined": "employer"}
_SAME = {
    "phone number": "phone", "mobile": "phone", "mobile number": "phone", "cell number": "phone", "number": "phone",
    "contact number": "phone",
    "email address": "email", "e-mail": "email", "home address": "address", "city": "home",
    "company": "employer", "work": "employer", "workplace": "employer",
    "wi-fi password": "wifi password", "birthday": "birthday", "title": "job", "role": "job",
    "job title": "job", "location": "home", "home city": "home",
}
SURE = 0.95  # below this the owner is asked whether a fact is right, and it does not count until then
ASK = 0.9
LEAST, REPLACE = 0.65, 0.7  # how sure the reader must be of a new fact, and of one that takes the place of another
_NO = re.compile(r"\bno\b\.?(?=:? (?:is |[A-Z]{0,5} ?\d))", re.I)  # "roll no 7" denies nothing
_CUT = re.compile(
    r"(?:,(?=\s+[^\d\s])|;|\s+(?:and|but|because|since|so|which|who|where|while|instead|anymore|any more|now|"
    r"these days|(?:last|this|next) (?:week(?:end)?|month|year|spring|summer|autumn|winter|\w+day)|"
    r"yesterday|today|recently|as of|starting|from now on|"
    r"though|although|with (?:my|a|an|some|\w+ \w+s)|from (?:this|next|now|last)|"
    r"for (?:work|my|a|the|our)|due to)\b|\s+[-\u2013\u2014]\s|\s\().*$",
    re.I | re.S,
)

# "My wife Orla teaches the harp", "en manaivi Valli ku sugar iruku".
# "en amma Sivakasi la" is a place.
_CALLED = re.compile(r"\b(?i:my|our|en|enga|mer[aie]|hamar[aie])((?: [a-z]+){1,3}) ([A-Z][a-z]{2,}) "
                    r"(?!(?:la|mein|in|se|and|or)\b|[A-Z])\w")
# "husband Teodor makes furniture": no "my" in front, so the word after the name must be an English verb, an age or "ka".
_CALLED_BARE = re.compile(r"^(?i:([a-z]+(?: [a-z]+)?)) ([A-Z][a-z]{2,})(?:, ?\d| (?:k[aieo]|ku)\b| "
                          r"(?:is|has|was|does|goes|[a-z]{3,}s)\b(?! (?:la|ku|mein)\b))")
_DAY = re.compile(r"(?:mon|tues|wednes|thurs|fri|satur|sun)day|" + "|".join(MONTHS), re.I)
_PET = re.compile(r"(?:dog|puppy|cat|kitten|parrot|bird|rabbit|hamster|horse|pony|goat|cow|tortoise|"
                  r"naai|poonai|kutt[ai]|billi)$", re.I)
_ALLERGIC = re.compile(rf"^(?P<entity>[A-Z][a-z]{{2,}}) is {_ADV}allergic to {_VALUE}")
_FIRST_PERSON = re.compile(r"\b(?:I|me|my|mine|we|our|us|naan|enn?aku|enn?a|ennoda|enga|naanga|"
                           r"main|mai|mujhe|mer[aie]|ham|hum|hamar[aie])\b", re.I)
# "house tax this year 2650": when it was so is not part of what it is.
_WHILE = re.compile(r" (?:(?:this|last|every|indha|intha|is|har) ?(?:year|month|week|time|quarter|varusham|maasam|vaaram|thadava|"
                    r"baar|saal|mahine|hafte)?|a (?:month|year|week))$", re.I)


def attribute_name(raw: str) -> str:
    name = re.sub(r"\s+", " ", raw.lower()).strip().replace("favourite", "favorite").replace("colour", "color")
    return _SAME.get(name, name)


def _tidy(value: str, attribute: str) -> str:
    if attribute != "address":
        value = _CUT.sub("", value)
    if attribute in ("employer", "home"):
        value = re.sub(r"\s+as (?:an?|the) .*$", "", value, flags=re.I | re.S)
    if attribute == "home":
        value = re.sub(r"(?<=\w) from .*$", "", value, flags=re.I | re.S)  # "moved to Rotterdam from Kiel"
    if attribute == "home" and (town := shorthand.TOWN.search(value)):  # "a flat in Indore"
        value = town[1]
    value = re.sub(r"^(?:called|named) (?=[A-Z])", "", value)
    value = value.strip().rstrip(".!,;:").strip("\"' ")
    return re.sub(r"^(?:a|an|the|to|on|at|in) (?=\S)", "", value)  # with a capital it is part of the value, as in "A negative"


def extract(text: str, speaker: str = "user", lasting: Callable[[str], bool] | None = None,
            known: shorthand.Known | None = None, judge: Callable[[str, str], bool] | None = None,
            read: Callable[[str], list[Reading]] | None = None,
            shown: Callable[[str], list[Reading] | None] | None = None) -> list[Fact]:
    """Facts stated outright by the speaker. Questions, guesses and plans are left alone.

    ``lasting`` decides if a sentence states something that stays true. With it, "my X is Y" counts for any X,
    not only for the names listed above. ``known`` holds the owner's current facts and turns on the reading of short notes.
    """
    facts: list[Fact] = []

    def add(entity: str, attribute: str, value: str, sentence: str, multi: bool, ends: bool = False, sure: float = 1.0) -> None:
        attribute = attribute_name(attribute)
        value = _tidy(value, attribute)
        if not value or len(value.split()) > (14 if attribute == "address" else 8):
            return
        name = (known or {}).get(("user", "name"), "") if (entity, attribute) == ("user", "name") else ""
        titled = entity == "user" and attribute == "name" and re.match(r"(?:mr|mrs|ms|miss|dr|prof)\b", value, re.I)
        if (name and name.lower() != value.lower() or titled) and not re.search(
                "name|call" if name else r"name|call|\bi'?m\b|\bi am\b", sentence, re.I):
            sure = min(sure, ASK)  # "it's Mr Quayle now" is seldom a new name for the owner
        fact = Fact(entity.lower(), attribute, value, sentence, multi, ends, sure)
        if not any((f.entity, f.attribute, f.value.lower()) == (fact.entity, attribute, value.lower())
                   for f in facts):
            facts.append(fact)

    def learned(sentence: str) -> None:
        """What the reader finds in one sentence, next to what the phrases found."""
        if known is None or read is None or shorthand.asks(sentence) or negated(_NO.sub("", sentence)):
            return
        if (m := _CALLED.search(sentence)) and not is_relative(m[2]) and is_relative(m[1].split()[-1]):
            add(m[1].strip(), "name", m[2], sentence, False)
        elif (m := _CALLED_BARE.search(sentence)) and is_relative(m[1].split()[-1]) and not (
                is_relative(m[2]) or _DAY.match(m[2])):
            add(m[1], "name", m[2], sentence, False)
        found = {(f.entity, f.attribute) for f in facts if f.text == sentence}  # the phrases below were surer of these
        for r in read(shorthand.greeted(sentence)):
            who, what, value = r.who, r.what, r.value
            first, _, rest = value.partition(" ")
            what = _WHILE.sub("", what)
            if (who, what) == ("user", "name") and any(
                    (f.entity, f.attribute, f.text) == ("user", "name", sentence) for f in facts):
                continue  # "I'm Wilhelmina but everyone says Mina"
            named = who.split()
            if (len(named) > 1 and is_relative(named[-2]) and named[-1].title() in re.findall(r"\w+", sentence)
                    and not is_relative(named[-1]) and (" ".join(named[:-1]), "name") not in found):
                add(" ".join(named[:-1]), "name", named[-1].title(), sentence, False, sure=r.sure)  # "my sister Ingrid moved"
            if who == "user" and what in ("home", "employer") and rest and r.sure < SURE and is_relative(first):
                who, value = first, rest  # "manaivi school" is the school of the wife
            if found and (what not in SLOTS or any(value.lower() in f.value.lower() for f in facts if f.text == sentence)):
                continue
            if near := [n for n, w in enumerate(who.split()) if is_relative(w)]:
                who = " ".join(who.split()[: near[-1] + 1])  # "sister Pavithra" is the sister
            elif who in ("i", "my", "we"):
                who = "user"
            elif who != "user" and what in SLOTS and what != "name" and who.isalpha() and who.title() in sentence.split():
                pass  # "Tariq is based in Salford" is about Tariq
            elif what == "name" and who != "user" and _PET.search(who):
                pass  # "got a cat called Simba"
            elif (who != "user" and who.isalpha() and who.title() in re.findall(r"\w+", sentence)
                  and attribute_name(shorthand.english(what)) in ("birthday", "anniversary")):
                pass  # "Shabnam ka birthday 5 September ko hai"
            elif who != "user":
                if found or what in SLOTS and what != "name":
                    continue
                if what == "name":
                    who, what = "user", who  # "my dentist is Dr Rao"
                elif re.search(rf"\b{re.escape(who)} {re.escape(what)}\b", sentence):
                    who, what = "user", f"{who} {what}"  # "shop rent 1150"; with a capital it may be a person
                else:
                    continue
            what = attribute_name(re.sub(r"['’]s$| (?:is|was|now|ippo|ipo|ab)$", "", what))
            if (english := attribute_name(shorthand.english(what))) in _SAME.values():
                what = english
            what = shorthand.meant(what, known) or what
            value = re.sub(r"^(?:(?i:now|ippo|ipo)|ab) (?=\S)", "", value)  # but not in "AB positive"
            sure = r.sure
            if (who, what) == ("user", "name") and value.lower() != known.get((who, what), "").lower():
                # "Dr Anwar retired, I see Dr Fenn now" names who the dentist was. Whether that is the change, the owner can say.
                took = [n for (w, n), v in known.items() if w == "user" and n != "name" and len(v) > 2 and v in sentence]
                if any(known[who, n] == value for n in took):
                    continue
                if len(took) == 1:
                    what, sure = took[0], ASK
            old = (who, what) in known
            if old and what not in SLOTS and sure == r.sure >= REPLACE:
                sure = 1.0  # a new figure for something already known: the label fits, so there is less to doubt
            elif what not in SLOTS and who == "user" and sure == r.sure >= 0.8 and judge and judge(
                    "figures", f"{shorthand.english(what)} {value}"):
                sure = 1.0  # a second judgement agrees that this label goes with a figure
            least = 0.5 if old and what not in SLOTS else LEAST
            if (who, what) in found or r.sure < least or old and (who, what) == ("user", "name"):
                continue
            if old and what in SLOTS and r.sure < REPLACE and not r.ended:
                continue
            if r.what not in SLOTS and who == "user" and not old and not r.ended and lasting and not lasting(sentence):
                if sure < SURE:
                    continue  # "Rice is 60 rupees" is no fact about the owner
                sure = ASK
            if (who, what) == ("user", "job") and judge and not judge("trades", sentence):
                continue  # "a hopeless cook" is no trade
            if r.ended:
                if now := known.get((who, what)):
                    add(who, what, now, sentence, False, ends=True, sure=r.sure)
            else:
                add(who, what, shorthand.place(value) if what in ("home", "employer") else value, sentence, False, sure=sure)

    for sentence in sentences(normalise_lines(text)):
        if sentence.endswith("?") or shorthand.TURNED_ROUND.match(sentence) or HEDGES.search(sentence):
            continue
        ended = False
        said = sentence  # facts quote the note as it was written
        told = shown(sentence) if shown and not shorthand.asks(sentence) and not negated(_NO.sub("", sentence)) else None
        if told is not None:  # the owner explained this wording, and that counts before anything else
            for r in told:
                add(r.who, r.what, r.value, sentence, False)
            continue
        if known is not None:
            short = shorthand.find(sentence, known, attribute_name, judge)
            for who, what, value, over in short:
                add(who, what, value, sentence, what == "allergy", ends=over)
            rest = shorthand.after_name(sentence) if short else ""
            for who, what, value, over in shorthand.find(rest, known, attribute_name, judge) if rest else ():
                add(who, what, value, sentence, what == "allergy", ends=over)
            if short and not rest:
                if not any(f.ends for f in facts):
                    learned(said)
                continue
            said, sentence = sentence, shorthand.plain(rest or sentence)
        for pattern, attribute in _ENDS:
            if m := pattern.search(sentence):
                add(speaker, attribute, m["value"], said, attribute == "allergy", ends=True)
                ended = True
        for pattern, attribute, multi in _PATTERNS:
            m = pattern.search(sentence)
            if m and attribute in ("home", "employer") and not shorthand.is_place(m["value"]):
                continue
            # "Moved to salem" or "moved to plan b", "call me ravi" or "call me later": without a capital it takes a judgement.
            if m and judge and attribute in ("home", "name") and not re.search("[A-Z]", value := _tidy(m["value"], attribute)):
                asked = ("settles", f"moved to {value}") if attribute == "home" else ("introduces", f"i am {value}")
                if not judge(*asked):
                    continue
            if m and not (ended or negated(m[0][: m.start("value") - m.start()])):
                add(speaker, attribute, m["value"], said, multi)
        kin = _KIN.search(sentence)
        kin = None if kin and _NOBODY.match(kin["entity"]) else kin
        if known is not None and (m := _KIN_NAME.search(sentence.rstrip(".! "))):
            add(m["entity"], "name", m["value"], said, False)
            continue
        if m := _KIN_PLACE.search(sentence):
            if is_relative(m["entity"].split()[-1].lower()) and shorthand.is_place(m["value"]):
                works = m["verb"].lower().startswith(("work", "join"))
                add(m["entity"], "employer" if works else "home", m["value"], said, False)
                continue
        for pattern in (_MY, _NAMED, _KIN, _THE, _BARE):
            m = kin if pattern is _KIN else None if kin and pattern in (_MY, _NAMED) else pattern.search(sentence)
            if pattern is _NAMED and m and _NOBODY.match(m["entity"]):
                continue
            if pattern is _BARE and not (m and lasting and lasting(sentence)):
                continue
            if not m or re.match(r"(?:not|n't|very|so|too|really|being|going)\b", m["value"], re.I):
                continue
            attr = m["attr"]
            # "My boss is tired" is not a name.
            if re.search(rf"(?:^| )(?:{_PERSON})$", attr, re.I) and not re.search(r"^\W*(?:an? |the )?[A-Z0-9]", m["value"]):
                continue
            # "My room is dirty" is about now. A number or a name says more.
            if lasting and pattern is _MY and not re.search(r"[A-Z\d]", m["value"]) and not lasting(m[0]):
                continue
            groups = m.groupdict()
            if pattern in (_NAMED, _KIN):
                entity = groups["entity"]
            elif pattern in (_MY, _BARE):
                entity = speaker
            else:
                entity = groups.get("of") or "world"
            add(entity, attr, m["value"], said, False)
        m = _MY_ANY.search(sentence)
        # "My son Zayan is allergic to eggs" is about Zayan.
        about_kin = m and " " in m["attr"] and is_relative(m["attr"].split()[0].lower())
        with_whom = m and re.match(r"with\b", m["value"], re.I)
        if (m and lasting and not (ended or kin or about_kin or with_whom or negated(sentence))
                and not any(f.text == said for f in facts)
                and len(_tidy(m["value"], "").split()) <= 5
                and (known is not None and _FIGURE.match(m["value"]) or lasting(sentence))):
            add(speaker, m["attr"], m["value"], said, False)
        m = _BARE_ANY.search(sentence)
        if m and judge and known is not None and not any(f.text == said for f in facts) and (
                (speaker, attribute_name(m["attr"])) in known or judge("figures", f"{m['attr']} {m['value']}")):
            add(speaker, m["attr"], m["value"], said, False)
        m = _NAMED_VERB.search(sentence)
        if m and m["entity"].split()[0] not in ("I", "He", "She", "They", "We", "It", "You", "Who", "That", "This"):
            add(m["entity"], _VERBS[m["verb"].lower()], m["value"], said, False)
        m = _ALLERGIC.search(sentence)
        if m and not (_NOBODY.match(m["entity"]) or _FIRST_PERSON.match(m["entity"])):
            add(m["entity"], "allergy", m["value"], said, True)
        if not ended:
            learned(said)
    return [_of_whom(f, known) for f in facts] if known else facts


def _of_whom(fact: Fact, known: shorthand.Known) -> Fact:
    """ "Kavya Infosys la velai paakura" is about Kavya when the owner has said who she is."""
    first = re.sub(r"['\u2019]s$", "", fact.text.split()[0]).strip(",.:").lower() if fact.text.split() else ""
    people = {v.split()[0].lower() for (who, what), v in known.items() if v and (
        what == "name" and who != "user" or who == "user" and is_relative(what.split()[-1]))}
    if (fact.entity == "user" and fact.attribute in SLOTS and fact.attribute != "name" and first in people
            and not _FIRST_PERSON.search(fact.text)):
        return replace(fact, entity=first)
    return fact


def normalise_lines(text: str) -> str:
    return "\n".join(normalise(line) for line in text.splitlines())


def check_proposal(proposal: dict[str, Any], evidence: str, speaker: str = "") -> tuple[bool, str]:
    """Accept a model-made fact only if the evidence text really supports it.

    Four checks: enough shared words, every exact value copied exactly, the subject is present, and
    denial or doubt in the evidence has not been dropped.
    """
    for field in ("entity", "attribute", "value", "text"):
        if not isinstance(proposal.get(field), str) or not proposal[field].strip():
            return False, f"field '{field}' is missing"
    claim = proposal["text"]
    missing = (anchors(claim) | anchors(proposal["value"])) - anchors(evidence)
    if missing:
        return False, "exact values are not in the source: " + ", ".join(sorted(missing))
    value = normalise(proposal["value"]).lower()
    # Tamil and other languages join endings to a name, so a value in another script may be part of a word.
    inside = not value.isascii() and len(value) >= 3 and value in normalise(evidence).lower()
    if not inside and containment(content_tokens(proposal["value"]), content_tokens(evidence)) < 1.0:
        return False, "the value is not in the source"
    claim_tokens = content_tokens(claim) - content_tokens(speaker)
    if claim_tokens and len(claim_tokens & content_tokens(evidence)) / len(claim_tokens) < 0.5:
        return False, "too few words in common with the source"
    entity = proposal["entity"].lower()
    if entity not in ("user", "world", speaker.lower()) and not set(words(entity)) & set(words(evidence)):
        return False, "the subject is not in the source"
    value_tokens = content_tokens(proposal["value"])
    near = [s for s in sentences(evidence) if value_tokens & content_tokens(s)] or [evidence]
    if all(negated(s) for s in near) and not negated(claim):
        return False, "the source denies it"
    if all(HEDGES.search(s) or s.endswith("?") for s in near) and not HEDGES.search(claim):
        return False, "the source is unsure about it"
    return True, "supported by the source"
