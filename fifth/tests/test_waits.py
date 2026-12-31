"""Which doubts need a person, and which only a file or newer logs. A wait that ends must really end the doubt."""
import json

from conftest import allow, event, role
from test_doubt import ACTIONS, APP, STEADY, only, rule, work

from trimguard import pr, report, schedules, start, waits
from trimguard.refine import Settings


def wait(c):
    return waits.answer(c.review)


def test_a_young_identity_waits_and_the_day_it_names_settles_it(shop):
    young = only(shop(APP, work(days=range(100, 121, 2)))[0])
    assert wait(young) == {"until": "2026-12-24", "give": [], "ask": 0}  # half of 90 days after 9 November
    before = only(shop(APP, work(days=range(100, 144, 2)))[0])
    after = only(shop(APP, work(days=range(100, 147, 2)))[0])
    assert before.tier == "review" and after.tier == "verified"


def test_somebody_who_may_be_gone_for_good_is_a_question(shop):
    c = only(shop(APP, [*work(days=range(10, 30, 2)), *work("other", days=STEADY)])[0])
    assert c.tier == "review" and wait(c)["ask"] == 1 and not wait(c)["until"]


def test_a_timetable_waits_for_its_next_run(shop):
    code = rule("cron(0 3 6 1 ? *)")
    c = only(shop(code, work())[0])
    assert wait(c) == {"until": "2027-01-06", "give": [], "ask": 0}
    ran = work(days=[*STEADY, *range(130, 161, 2)]) + [event("app", "ec2", "RunInstances", day=158)]
    c = only(shop(code, ran)[0])
    assert not any("next runs" in r for r in c.review) and "ec2:RunInstances" in {d.action for d in c.decisions if d.verdict == "used"}


def test_work_that_began_the_day_after_a_run_was_not_that_run():
    span = "2026-08-01T00:00:00Z", "2026-12-01T00:00:00Z"
    days = {f"2026-11-{d:02}" for d in range(9, 30)}
    said = schedules.missed("cron(8 10 8 3,11 ? *)", *span, days)
    assert "was due on 2026-11-08" in said and said.until == "2027-03-08"
    assert schedules.missed("cron(8 10 8 3,11 ? *)", *span, days | {"2026-11-07"}) is None
    assert schedules.missed("cron(8 10 8 3,11 ? *)", *span, set())


def test_a_missing_file_is_named(shop):
    c = only(shop(APP, work(), trail=None)[0])
    assert wait(c)["give"] == ["the trail's settings (--trail)"] and not wait(c)["ask"]


def test_a_question_is_never_hidden_behind_a_wait():
    mixed = [waits.later("a", "2027-01-01"), waits.give("b", "a file"), "somebody has to look"]
    assert waits.answer(mixed) == {"until": "2027-01-01", "give": ["a file"], "ask": 1} and not waits.said(waits.answer(mixed))
    assert waits.groups([waits.answer(mixed), waits.answer(mixed[:2]), waits.answer(mixed[:1]), {}]) == {"ask": 1, "give": 1, "until": 1}


def test_the_screen_and_the_pull_request_say_so(shop, tmp_path):
    result, _ = shop(APP, work(days=range(100, 121, 2)))
    data = json.loads(json.dumps(report.data(result, result.root, "")))
    said = start.summary(data, [], tmp_path)
    assert "wait " in said and "the first on 2026-12-24" in said
    text = pr.body(result, result.root)
    assert "Nobody has to be asked for now" in text and "2026\\-12\\-24" in text.replace("2026-12-24", "2026\\-12\\-24")


def test_keep_unsure_keeps_what_no_log_can_show(shop):
    code = role(allow(["ec2:*"]))
    strict, soft = only(shop(code, work())[0]), only(shop(code, work(), settings=Settings(keep_unsure=True))[0])
    left = {d.action for d in strict.decisions if d.verdict == "assumed"}
    assert strict.tier == "review" and left and wait(strict)["ask"]
    assert soft.tier == "verified" and left <= {d.action for d in soft.decisions if d.verdict == "keep"}
    assert len(ACTIONS) and soft.proof["proved"] and soft.count("unused") == strict.count("unused")
