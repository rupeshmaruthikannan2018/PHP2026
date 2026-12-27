"""A portal's own words: the model names the lists, code checks what it can, and nobody's data is sent."""

import asyncio

from agentsec import domain
from agentsec.labels import Labels
from agentsec.models import Element, Observation, Table

MINE = Table(title="What I study", headers=["Paper", "Meets"], rows=[["CS-201", "Mon 10:00-11:00"]])
OFFER = Table(title="Choice papers", headers=["Paper", "Meets", "Open places"], rows=[["CS-305", "Tue 14:00-15:30", "12"]])


class Same:
    async def run(self, obs):
        return obs


def look(answer, *tables, links=()):
    sent = []

    async def ask(text):
        sent.append(text)
        if isinstance(answer, Exception):
            raise answer
        return answer

    obs = Observation(url="http://x/", title="Home", tables=list(tables), elements=[Element(role="link", name=n, state="visible") for n in links])
    labels = Labels(Same(), ask)
    return asyncio.run(labels.run(obs)), labels, sent


def test_the_rules_read_a_portal_with_its_own_words():
    out, labels, sent = look({"1": "enrolled", "2": {"is": "enrolled", "columns": ["code", "time"]}, "3": {"is": "offered", "columns": ["code", "time", "seats"]}}, MINE, OFFER, links=["What I do"])
    assert domain.enrolled_codes(out.tables) == {"CS-201"}
    assert domain.offers(out.tables)["CS-305"].seats == 12
    assert "enrolled" in labels.purpose("What I do")
    assert "CS-201" not in sent[0] and "10:00" not in sent[0]  # only headings and types leave


def test_code_overrules_the_model_about_columns():
    out, _, _ = look({"1": {"is": "offered", "columns": ["seats", "code"]}}, MINE)
    assert "code" not in out.tables[0].headers[1]


def test_no_answer_or_nonsense_changes_nothing():
    for answer in (RuntimeError(), {}, {"1": 5}, {"1": {"is": ["x"], "columns": "code"}}):
        assert look(answer, MINE)[0].tables == [MINE]


def test_usual_words_are_not_asked_about():
    assert look({}, Table(title="My courses", headers=["Course code", "Slot"], rows=[["CS-201", "Mon 10:00-11:00"]]), links=["Fees", "Logout"])[2] == []
