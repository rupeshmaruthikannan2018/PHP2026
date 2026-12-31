"""Round ten: facts in any wording, teaching by example, and notes that erase themselves."""

import json
import os
import sqlite3

import pytest

from second_memory import Memory, backup
from second_memory.trust import Origin

DAY = 86400.0
FOLDER = os.environ.get("SECOND_TEST_MODEL", "")
real = pytest.mark.skipif(not FOLDER, reason="needs the small model: set SECOND_TEST_MODEL")


@pytest.fixture(scope="module")
def real_model():
    from second_memory.dense import SmallModel

    return SmallModel(FOLDER)


class Clock:
    now = 1_760_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def m(real_model, clock):
    with Memory(key=b"k" * 32, embedder=real_model, clock=clock) as memory:
        yield memory


def say(m, text):
    return m.remember("a", text, origin="user").id


@real
@pytest.mark.parametrize("note, who, what, value", [
    ("dad is a tailor", "dad", "job", "tailor"),
    ("मेरे पति बैंक में काम करते हैं", "पति", "employer", "बैंक"),
    ("en manaivi school la velai paakura", "manaivi", "employer", "school"),
])
def test_facts_in_wordings_nobody_listed(m, note, who, what, value):
    r = m.remember("a", note, origin="user")
    asked = {(x["entity"], x["attribute"]): x["value"] for x in r.unsure}  # what is less sure is asked, not believed
    assert m.profile("a").get(who, {}).get(what, asked.get((who, what))) == value


@real
@pytest.mark.parametrize("note", ["I want to work at Google", "she lives in Leeds", "मेरी बेटी डॉक्टर बनना चाहती है",
                                  "do I live in Leeds", "I don't work at Zoho", "told Ravi I am busy"])
def test_plans_questions_and_others_are_not_facts(m, note):
    say(m, note)
    assert m.profile("a") == {}


@real
def test_text_from_outside_is_not_read_as_the_owner(m):
    m.remember("a", "my wife works at a bank and I live in Leeds", origin="web", source="x.example")
    assert "user" not in m.profile("a") and "wife" not in m.profile("a")


@real
def test_one_example_teaches_a_wording(m):
    shown = say(m, "Ravi fixes my car")
    assert m.profile("a") == {}
    m.teach("a", shown, "mechanic", "Ravi")
    assert m.profile("a")["user"] == {"mechanic": "Ravi"}
    say(m, "Mohan fixes my car now")
    assert m.profile("a")["user"] == {"mechanic": "Mohan"}
    say(m, "my car is a red Swift")
    assert m.profile("a")["user"]["mechanic"] == "Mohan"


@real
def test_what_was_taught_goes_with_the_note(m):
    note = m.teach("a", say(m, "Ravi fixes my car"), "mechanic", "Ravi")
    assert m.forget("a", [note.id]).verified
    assert m.explained("a") == [] and not m.mind._told
    say(m, "Mohan fixes my car now")
    assert m.profile("a") == {}


@real
def test_a_wrong_fact_is_taken_back_and_not_made_again(m):
    say(m, "I live in Salem")
    wrong = say(m, "I moved to Goa in my dreams")
    assert m.profile("a")["user"]["home"] != "Salem"
    m.teach("a", wrong, "")
    assert m.profile("a")["user"]["home"] == "Salem"
    say(m, "I moved to Paris in my dreams")
    assert m.profile("a")["user"]["home"] == "Salem"


def test_teaching_works_without_the_model_for_the_same_note(tmp_path):
    with Memory(tmp_path / "m.db", key=b"k" * 32) as m:
        note = say(m, "Kumar cuts hair for my wife")
        m.teach("a", note, "wife's barber", "Kumar")
        assert m.profile("a") == {"wife": {"barber": "Kumar"}}


@pytest.mark.parametrize("what, value", [("mechanic", ""), ("mechanic", "Suresh"), ("mechanic", "fix")])
def test_only_words_of_the_note_can_be_the_value(what, value):
    with Memory(key=b"k" * 32) as m:
        note = say(m, "Ravi fixes my car")
        with pytest.raises(ValueError):
            m.teach("a", note, what, value)
        assert m.get("a", note).text == "Ravi fixes my car"  # nothing was lost on the way


def test_only_the_owners_notes_can_be_explained():
    with Memory(key=b"k" * 32) as m:
        note = m.remember("a", "Ravi fixes cars", origin="web").id
        with pytest.raises(ValueError):
            m.teach("a", note, "mechanic", "Ravi")


def test_a_note_erases_itself_and_gives_back_what_it_replaced(tmp_path, clock):
    path = tmp_path / "m.db"
    with Memory(path, key=b"k" * 32, clock=clock) as m:
        say(m, "I live in Salem")
        note = say(m, "I live in Zanzibar")
        m.erase_on("a", note, clock.now + 3 * DAY)
        assert m.profile("a")["user"]["home"] == "Zanzibar" and m.verify().ok
        clock.now += 2 * DAY
        assert m.expire() == []
        clock.now += 2 * DAY
        assert not [h for h in m.recall("a", "Zanzibar").hits if "Zanzibar" in h.item.text]
        assert m.profile("a")["user"]["home"] == "Salem" and m.verify().ok
        m.rebuild()
        assert m.verify().ok
    assert b"Zanzibar" not in path.read_bytes()


def test_a_date_can_be_taken_off_and_must_lie_ahead(clock):
    with Memory(key=b"k" * 32, clock=clock) as m:
        note = say(m, "the door code is 4471")
        with pytest.raises(ValueError):
            m.erase_on("a", note, clock.now - 1)
        m.erase_on("a", note, clock.now + DAY)
        assert m.get("a", note).until == clock.now + DAY
        m.erase_on("a", note, None)
        clock.now += 9 * DAY
        assert m.expire() == [] and m.get("a", note).until is None


def test_nobody_can_erase_by_changing_the_table(tmp_path, clock):
    path = tmp_path / "m.db"
    with Memory(path, key=b"k" * 32, clock=clock) as m:
        note = say(m, "the door code is 4471")
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO timers VALUES(?,?)", (note, 1.0))
    with Memory(path, key=b"k" * 32, clock=clock) as m:
        assert m.expire() == [] and m.get("a", note)
        assert not m.verify().ok


def test_the_date_and_the_lesson_survive_an_edit_and_a_backup(clock):
    with Memory(key=b"k" * 32, clock=clock) as m, Memory(key=b"j" * 32, clock=clock) as other:
        note = m.teach("a", say(m, "Ravi fixes my car"), "mechanic", "Ravi")
        m.erase_on("a", note.id, clock.now + DAY)
        edited = m.correct("a", note.id, "Ravi fixes my car. He is near the bridge.")
        assert edited.until == clock.now + DAY and m.profile("a")["user"]["mechanic"] == "Ravi"
        backup.restore(other, "a", json.loads(json.dumps(backup.make(m, "a"))), mine=True)
        assert other.verify().ok and [x.what for x in other.explained("a")] == ["mechanic"]
        clock.now += 2 * DAY
        assert other.expire() and other.items("a") == [] and Origin.USER == "user"
