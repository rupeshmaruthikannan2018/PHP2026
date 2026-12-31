"""What the reader is not sure of is asked, not believed, and one box takes notes and questions."""

import os

import pytest

from second_memory import Memory
from second_memory.forgetting import is_question
from second_memory.reading import Reading

FOLDER = os.environ.get("SECOND_TEST_MODEL", "")
real = pytest.mark.skipif(not FOLDER, reason="needs the small model: set SECOND_TEST_MODEL")


@pytest.fixture(scope="module")
def model():
    from second_memory.dense import SmallModel

    return SmallModel(FOLDER)


@pytest.fixture
def smart(model):
    with Memory(key=b"k" * 32, embedder=model) as memory:
        yield memory


@pytest.fixture
def unsure(smart, monkeypatch):
    """A reader that is fairly sure, but not quite, that every note tells a job."""
    reading = [Reading("user", "job", "welder", 0.8)]
    monkeypatch.setattr(smart.mind, "read_facts", lambda s: reading if "welder" in s else [])
    monkeypatch.setattr(type(smart.mind), "judge", _yes(type(smart.mind).judge))
    return smart


def _yes(judge):
    def work(self, question, text, *rest, **more):
        found = judge(self, question, text, *rest, **more)
        return type(found)(True, 1.0) if question == "trades" else found
    return work


NOTE = "welder jobs keep the wolf from the door"


@real
def test_an_unsure_fact_waits_for_a_yes(unsure):
    r = unsure.remember("a", NOTE, origin="user")
    assert r.unsure == [{"entity": "user", "attribute": "job", "value": "welder"}] == unsure.unsure("a", r.id)
    assert "job" not in unsure.profile("a").get("user", {})
    unsure.confirm("a", r.id, "user", "job", "welder")
    assert unsure.profile("a")["user"]["job"] == "welder"
    assert unsure.unsure("a", r.id) == []
    assert unsure.verify().ok


@real
def test_erasing_the_note_erases_what_was_confirmed(unsure):
    r = unsure.remember("a", NOTE, origin="user")
    unsure.confirm("a", r.id, "user", "job", "welder")
    unsure.forget("a", ids=[r.id])
    assert unsure.profile("a") == {}


@real
def test_only_what_the_note_says_can_be_confirmed(unsure):
    r = unsure.remember("a", NOTE, origin="user")
    with pytest.raises(ValueError):
        unsure.confirm("a", r.id, "user", "job", "pilot")


@real
def test_outside_text_is_never_offered_as_a_fact(unsure):
    r = unsure.remember("a", NOTE, origin="web", source="x.example")
    assert r.unsure == [] == unsure.unsure("a", r.id)
    with pytest.raises(ValueError):
        unsure.confirm("a", r.id, "user", "job", "welder")


@real
@pytest.mark.parametrize("text, asks", [
    ("where do i live", True), ("my shoe size", True), ("en vandi number enna", True), ("मेरा किराया कितना है", True),
    ("The rent is due. When did I pay it last?", True), ("did the plumber come", True),
    ("I live in Chennai", False), ("my shoe size is 9", False),
    ("en vandi number TN 38 4410", False), ("मेरा किराया 7000 है", False),
    ("sold the old car", False), ("What a day. The boiler broke again.", False)])
def test_one_box_tells_a_question_from_a_note(smart, text, asks):
    assert is_question(smart, text) is asks


def test_questions_are_known_without_a_model():
    with Memory(key=b"k" * 32) as plain:
        assert is_question(plain, "where do I live") and not is_question(plain, "I live in Chennai")


@real
@pytest.mark.parametrize("notes, who, what, value", [
    (["flatshare in Bristol", "mum's in Dover"], "user", "home", "Bristol"),
    (["my blood group is O positive", "en blood group AB positive"], "user", "blood group", "AB positive"),
    (["I live in Karur", "kal shaadi mein jaana hai"], "user", "home", "Karur")])
def test_a_note_about_someone_or_something_else_changes_nothing(smart, notes, who, what, value):
    for n in notes:
        smart.remember("a", n, origin="user")
    assert smart.profile("a")[who][what] == value


@real
def test_a_change_that_names_the_old_value_is_asked_about(smart):
    smart.remember("a", "my dentist is Dr Rao", origin="user")
    r = smart.remember("a", "Dr Rao retired, I see Dr Bell now", origin="user")
    assert r.unsure == [{"entity": "user", "attribute": "dentist", "value": "Dr Bell"}]


@real
@pytest.mark.parametrize("notes, what, value", [
    (["rent is 610", "rent now 655"], "rent", "655"), (["vaadagai 8000", "vaadagai ippo 8800"], "vaadagai", "8800"),
    (["dukaan ka kiraya 7000", "dukaan ka kiraya ab 7600"], "dukaan ka kiraya", "7600")])
def test_now_is_not_part_of_the_label(smart, notes, what, value):
    for n in notes:
        smart.remember("a", n, origin="user")
    assert smart.profile("a")["user"] == {what: value}


@real
@pytest.mark.parametrize("note, value", [("allergic to walnuts", "walnuts"), ("mujhe doodh se allergy hai", "doodh"),
                                         ("मुझे अंडे से एलर्जी है", "अंडे"), ("எனக்கு இறால் அலர்ஜி", "இறால்")])
def test_allergies_add_up(smart, note, value):
    smart.remember("a", "I'm allergic to dust", origin="user")
    smart.remember("a", note, origin="user")
    assert sorted(smart.profile("a")["user"]["allergy"]) == sorted(["dust", value])


@real
def test_a_new_plumber_is_not_a_new_name(smart):
    smart.remember("a", "I'm Lena", origin="user")
    smart.remember("a", "swapped plumbers, it's Mr Hill now", origin="user")
    assert smart.profile("a")["user"]["name"] == "Lena"
