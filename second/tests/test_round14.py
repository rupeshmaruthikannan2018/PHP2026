"""Found by tester rounds 14 to 17, and by asking for whole kinds of information in long chats."""

import os

import pytest

from second_memory import Memory
from second_memory.forgetting import _things, plan
from second_memory.text import glossed, own_parts, romanised, same_meaning


def test_a_sentence_is_read_part_by_part():
    assert own_parts("I mentor two juniors, so keep it short") == ["I mentor two juniors"]
    assert own_parts("Print it twice, please") == ["Print it twice, please"]
    assert own_parts("I live in Pune now, since I work nights at the mill") == ["I live in Pune now", "I work nights at the mill"]


def test_a_list_of_things_is_not_a_whole_kind():
    assert len(_things("My planner, my herb garden and my chess club are private, delete those")) == 3
    assert _things("Forget all my health information") == []


def test_everyday_words_across_languages():
    assert "kiraya" in same_meaning("rent") and "rent" in same_meaning("kiraya")
    assert "salary" in same_meaning("சம்பளத்தில்")
    assert same_meaning("salary") and "wage" not in same_meaning("salary")
    assert romanised("sambalam 27000 aagiduchu") and not romanised("my salary is late")
    assert glossed("maathirai kaalai la") == "medicine morning la"
    assert glossed("my head hurts") == "my head hurts"


FOLDER = os.environ.get("SECOND_TEST_MODEL", "")
needs_model = pytest.mark.skipif(not FOLDER, reason="needs the small language model")


@pytest.fixture(scope="module")
def model():
    from second_memory.dense import SmallModel

    return SmallModel(FOLDER)


def home(model, *notes):
    with Memory(key=b"k" * 32, embedder=model) as m:
        for n in notes:
            m.remember("a", n, origin="user")
        return m.profile("a").get("user", {})


@needs_model
@pytest.mark.parametrize(("notes", "what", "value"), [
    (("im 20", "21 now"), "age", "21"),
    (("I turned 41 in May",), "age", "41"),
    (("shop rent 22000", "shop rent 25000 now"), "shop rent", "25000"),
    (("en sambalam 24000", "sambalam 27000 aagiduchu"), "sambalam", "27000"),
    (("मैं इंदौर में रहती हूँ", "अब मैं भोपाल में रहती हूँ"), "home", "भोपाल"),
    (("I'm Grace, I work as a librarian",), "job", "librarian"),
    (("I'm Grace, I work as a librarian",), "name", "Grace"),
    (("phone 98190 44521", "new phone 90040 77812"), "phone", "90040 77812"),
    (("shifted from hostel to a pg in Indore",), "home", "Indore"),
])
def test_new_ways_of_saying_a_fact(model, notes, what, value):
    assert home(model, *notes).get(what) == value


@needs_model
@pytest.mark.parametrize("note", ["call me old fashioned", "naan pavam", "21 now", "call me later", "मैं ठीक हूँ"])
def test_not_a_fact(model, note):
    assert not home(model, note)


@needs_model
def test_whole_kind_in_a_chat(model):
    with Memory(key=b"k" * 32, embedder=model) as m:
        health = "I manage mild asthma with an inhaler, so please keep the hike short."
        work = "I mentor two junior engineers, so I like short lists."
        for text in (health, work, "Could you add a packing list?"):
            m.remember("a", text, origin="user", kind="episode")
        m.remember("a", "Pack your asthma inhaler for the hike.", origin="agent", kind="episode")
        found = plan(m, "a", "Please delete all the health information you have about me.")
        assert health in {x.sentence for x in found.matches}
        assert work not in {x.sentence for x in found.matches}
        listed = {x.sentence for x in [*found.matches, *found.maybe]}
        assert "Pack your asthma inhaler for the hike." in listed


@needs_model
def test_a_word_that_is_there_says_more_than_likeness(model):
    with Memory(key=b"k" * 32, embedder=model) as m:
        for note in ("kadan 40000 bank la vaanginen", "naan Erode la iruken", "bike ku petrol potachu"):
            m.remember("a", note, origin="user")
        assert [x.text for x in plan(m, "a", "en kadan pathi marandhudu").matches] == ["kadan 40000 bank la vaanginen"]


@needs_model
def test_a_question_finds_the_note_in_another_language(model):
    with Memory(key=b"k" * 32, embedder=model) as m:
        for note in ("ghar ka kiraya 8500 hai", "mujhe chai pasand hai", "aaj baarish hui"):
            m.remember("a", note, origin="user")
        r = m.recall("a", "how much is my rent")
        assert r.answerable and "8500" in r.hits[0].item.text
        assert not m.recall("a", "what is my passport number").answerable
