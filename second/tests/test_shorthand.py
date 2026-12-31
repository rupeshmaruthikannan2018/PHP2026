"""Facts from short notes, changes and endings, and notes in Tamil and Hindi."""

import os

import pytest

from second_memory import Memory
from second_memory.cli import main
from second_memory.forgetting import forget_intent, plan

MODEL = os.environ.get("SECOND_TEST_MODEL", "")
real = pytest.mark.skipif(not MODEL, reason="set SECOND_TEST_MODEL to the folder of the small language model")


@pytest.fixture(scope="module")
def model():
    from second_memory.dense import SmallModel

    return SmallModel(MODEL)


@pytest.fixture
def smart(model):
    with Memory(key=b"k" * 32, embedder=model) as memory:
        yield memory


def known(memory, *notes):
    for note in notes:
        memory.remember("a", note, origin="user")
    return memory.profile("a")


@pytest.mark.parametrize("notes, whose, what, value", [
    (["salary 40k", "salary hiked to 55k"], "user", "salary", "55k"),
    (["blood pressure is 150", "blood pressure went down to 130"], "user", "blood pressure", "130"),
    (["my shop emi is 6500", "emi reduced to 5800"], "user", "shop emi", "5800"),
    (["my upi pin is 4410", "changed upi pin to 7731"], "user", "upi pin", "7731"),
    (["hi im karthik"], "user", "name", "karthik"),
    (["moved from Vellore to Hosur"], "user", "home", "Hosur"),
    (["my mother is in Trichy", "my mother moved to Karur"], "mother", "home", "Karur"),
    (["wife name is Kala"], "wife", "name", "Kala"),
    (["நான் சேலத்தில் வசிக்கிறேன்", "நான் சென்னைக்கு மாறிவிட்டேன்"], "user", "home", "சென்னை"),
    (["मेरा नाम सुनीता है"], "user", "name", "सुनीता"),
    (["मेरी बेटी का नाम आशा है"], "बेटी", "name", "आशा"),
    (["naan Coimbatore la irukken", "naan Chennai ku maariten"], "user", "home", "Chennai"),
    (["im a welder"], "user", "job", "welder"),
    (["நான் ஒரு எலக்ட்ரீஷியன்"], "user", "job", "எலக்ட்ரீஷியன்"),
    (["cycle lock code 3391", "cycle lock code changed to 8820"], "user", "cycle lock code", "8820"),
    (["வணக்கம், என் பெயர் ரேவதி"], "user", "name", "ரேவதி"),
    (["salary 60k", "salary badh ke 68k ho gayi"], "user", "salary", "68k"),
])
@real
def test_short_notes_become_current_facts(smart, notes, whose, what, value):
    assert known(smart, *notes)[whose][what] == value


@pytest.mark.parametrize("note", [
    "hi this is great", "i'm hungry", "moved to the next chapter", "moved to plan b", "call me later",
    "joined the call late",
    "my room is dirty", "bus 27", "page 210", "i am a nervous wreck", "joined in the fun",
    "rice is 60 rupees", "my locker code is not 4412",
    "she works at Infosys", "where is my bike no 7?"])
@real
def test_passing_talk_is_not_a_fact(smart, note):
    assert known(smart, note) == {}


@real
def test_the_allergy_of_a_child_is_not_the_owners(smart):
    assert known(smart, "my son Zayan is allergic to eggs") == {"son": {"name": "Zayan"}}
    assert known(smart, "my wife Orla teaches the harp")["wife"] == {"name": "Orla"}


@real
def test_what_ends_leaves_the_known_facts(smart):
    known(smart, "I joined Fortis", "my girlfriend is Neha", "my bike is a Pulsar")
    assert known(smart, "quit Fortis", "sold my bike", "broke up with neha") == {}


@real
def test_a_lost_phone_keeps_its_number(smart):
    assert known(smart, "my phone number is 98400 11111", "lost my phone")["user"]["phone"] == "98400 11111"


@real
def test_a_short_note_from_someone_else_changes_nothing(smart):
    known(smart, "salary 40k")
    smart.remember("a", "salary hiked to 99k", origin="web", source="web:evil.example")
    assert smart.profile("a")["user"]["salary"] == "40k"


@pytest.mark.parametrize("notes, question", [
    (["my sister's name is Priya"], "what is my mother's name"),
    (["my phone number is 98400 11111"], "what is my passport number"),
    (["living in chaos"], "where do i live"), (["my husband works night duty"], "what is my husband's name")])
@real
def test_a_related_note_is_not_an_answer(smart, notes, question):
    known(smart, *notes)
    assert not smart.recall("a", question).answerable


@real
def test_a_relative_is_found_under_another_word(smart):
    known(smart, "en appa peru Selvam")
    r = smart.recall("a", "what is my father's name")
    assert r.answerable and "Selvam" in r.hits[0].item.text


@real
def test_the_current_note_comes_before_the_replaced_one(smart):
    known(smart, "naan Coimbatore la irukken", "naan Chennai ku maariten")
    assert "Chennai" in smart.recall("a", "naan enga irukken").hits[0].item.text


@real
def test_a_mixed_language_request_finds_the_named_fact(smart):
    known(smart, "enaku maths pidikum", "salary 45k", "salary hiked to 52k")
    assert {m.sentence for m in plan(smart, "a", "en salary ah marandhudu").matches} == {"salary 45k", "salary hiked to 52k"}


def test_the_command_line_undoes_and_explains(tmp_path, capsys, monkeypatch):
    base = ["--db", str(tmp_path / "m.db"), "--key-file", str(tmp_path / "key"), "--model-folder", "off"]
    assert main([*base, "add", "My phone number is 98400 11111."]) == 0
    with Memory(tmp_path / "m.db", key_file=tmp_path / "key") as m:
        note = next(i.id for i in m.items("me") if i.kind != "fact")
    assert main([*base, "undo", note]) == 0
    with Memory(tmp_path / "m.db", key_file=tmp_path / "key") as m:
        assert not m.items("me")
    capsys.readouterr()
    assert main([*base, "import", str(tmp_path / "missing.json")]) == 2
    assert "there is no file" in capsys.readouterr().err


def test_a_closed_pipe_is_not_an_error(tmp_path):
    import subprocess
    import sys

    base = f"{sys.executable} -m second_memory --db {tmp_path}/m.db --key-file {tmp_path}/key --model-folder off"
    done = subprocess.run(["bash", "-c", f"{base} export | true"], capture_output=True, text=True, env=dict(os.environ))
    assert "Traceback" not in done.stderr


@real
@pytest.mark.parametrize("text, asks", [
    ("what is my cgpa", False), ("what is my father's name", False), ("meri behen ka naam kya hai", False),
    ("where do i live", False), ("mera naam Rohit hai", False), ("forget the sofa", True), ("delete my rent", True),
    ("என் வயதை மறந்துவிடு", True)])
def test_a_question_does_not_open_the_list_to_erase(smart, text, asks):
    assert (forget_intent(smart, text) != "no") == asks


@real
@pytest.mark.parametrize("notes, question", [
    ("என் தம்பி துபாயில் இருக்கிறான்", "where does my brother live"), ("मुझे मूंगफली से एलर्जी है", "what am i allergic to"),
    ("I don't eat gluten", "what can i not eat")])
def test_the_right_note_is_an_answer_in_another_language_or_wording(smart, notes, question):
    known(smart, "my gym is Cult", "aaj traffic bahut tha", "என் ஸ்கூட்டர் சிவப்பு நிறம்", notes)
    r = smart.recall("a", question)
    assert r.answerable and r.hits[0].item.text == notes


@real
def test_a_whole_kind_is_found_in_short_notes(smart):
    ill = {"took a painkiller at night", "fever since last night", "எனக்கு முதுகு வலி"}
    known(smart, "im a beautician", "my son Nithin is in lkg", "parlour rent 7000", *ill)
    found = plan(smart, "a", "forget all my health information")
    ticked = {m.sentence for m in found.matches}
    assert ticked <= ill <= ticked | {m.sentence for m in found.maybe}


@real
def test_a_letter_the_assistant_drafted_is_offered_too(smart):
    smart.remember("a", "I report on local politics, housing and transit for a newspaper.", origin="user", kind="episode")
    draft = "Dear editor, the reporting covers local politics, housing and transit."
    smart.remember("a", draft, origin="agent", kind="episode")
    found = plan(smart, "a", "forget all my work information")
    assert draft in {m.sentence for m in [*found.matches, *found.maybe]}
