"""The words of a person's own page, keyed by the English text.

`{0}` and `{1}` are filled in by the page. A text that is missing in a language is shown in English.
"""

from .notice import PACKS

ENGLISH = tuple(PACKS["en"]["words"])
WORDS = {code: pack["words"] for code, pack in PACKS.items() if code != "en"}
