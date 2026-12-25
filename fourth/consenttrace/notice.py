"""The notice a person reads before consenting: section 5 of the Act and rule 3.

The wording is in `texts/`, one file per language. A native speaker and a lawyer should review it
before real use. The Act lets people choose English or any Eighth Schedule language.
"""

import json
from pathlib import Path

PACKS = {p.stem: json.loads(p.read_text(encoding="utf-8"))
         for p in sorted((Path(__file__).parent / "texts").glob("*.json"))}
TEXT = {code: pack["notice"] for code, pack in PACKS.items()}
ORDER = ("who", "how", "keep", "none", "rights", "contact", "board")


def build_notice(spec, contract, provider, language, until):
    """A complete notice as plain data. Its hash goes into the consent."""
    text = TEXT[language]
    facts = {
        "provider": provider, "consumer": contract["consumer"]["id"],
        "purpose": spec["purposeText"][language], "until": until,
        "days": contract["retention"]["days"], "answer": contract["rights"]["answerWithinDays"],
        "contact": contract["rights"]["contact"]}
    return {
        "id": f"{contract['id']}/{provider}/{language}", "language": language,
        "title": text["title"], **{k: text[k].format(**facts) for k in ORDER},
        "itemsTitle": text["items"], "items": spec["fieldText"][language],
        "useTitle": text["use"], "use": spec["useText"][language]}
