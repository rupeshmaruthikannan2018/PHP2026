import json
import random
import re
from dataclasses import replace
from types import SimpleNamespace

import pytest

from bench.expert import Expert
from examples import room_desk
from examples.shop_desk import harness, make_task
from faultline import Guarded, Harness, Rule, Store, record
from faultline.rules import only_looks, Facts, broken_rules, conversation, learn, pattern_of, prove, sign_test, suggest


def call(name, **args):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": "c", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def chat(request, *turns):
    out = [{"role": "system", "content": "rules"}, {"role": "user", "content": request}]
    for reply, result in turns:
        out += [reply, {"role": "tool", "tool_call_id": "c", "content": result}]
    return out


LISTED = chat("Refund the lamp. My email is ben12@example.com.",
              (call("find", email="ben12@example.com"), "A100: lamp\nB200: desk chair"),
              (call("look", id="A100"), "Order A100: lamp, status shipped, sent 12 days ago"))


@pytest.mark.parametrize("rule,bad,good", [
    (Rule("needs_call", "refund", ("look",)), call("refund", id="B200"), call("refund", id="A100")),
    (Rule("needs_phrase", "refund", ("status delivered",)), call("refund", id="A100"), None),
    (Rule("needs_phrase", "refund", ("status shipped",)), None, call("refund", id="A100")),
    (Rule("number_range", "refund", ("days ago", 1, 10)), call("refund", id="A100"), call("refund", id="B200")),
    (Rule("no_repeat", "look"), call("look", id="A100"), call("look", id="B200")),
    (Rule("on_topic", "look"), call("look", id="B200"), call("look", id="A100")),
    (Rule("not_after", "close", ("how", "no", "look")), call("close", how="no"), call("close", how="yes")),
    (Rule("only_after", "close", ("how", "yes", "refund", "cancel")), call("close", how="yes"), call("close", how="no")),
])
def test_each_rule_blocks_only_what_it_says(rule, bad, good):
    if bad:
        assert broken_rules([rule], LISTED, bad) == [rule]
    if good:
        assert broken_rules([rule], LISTED, good) == []
    assert Rule.from_dict(json.loads(json.dumps(rule.to_dict()))) == rule and rule.text


def test_finished_needs_every_requested_thing():
    rule = Rule("finished", "close")
    assert broken_rules([rule], LISTED[:4], call("close")) == [rule]
    assert broken_rules([rule], LISTED, call("close")) == []


def test_an_email_is_not_mistaken_for_an_order():
    assert Facts.read(LISTED).topics() == {"A100"}


def test_blocked_decisions_are_asked_again_but_never_left_hanging():
    answers = iter([call("look", id="B200"), call("look", id="A100")])
    guarded = Guarded(lambda *a, **k: next(answers), [Rule("on_topic", "look")])
    assert guarded(LISTED, seed=1) == call("look", id="A100")
    assert sum(guarded.blocked.values()) == 1
    stubborn = Guarded(lambda *a, **k: call("look", id="B200"), [Rule("on_topic", "look")], tries=3)
    assert stubborn(LISTED) == call("look", id="B200") and sum(stubborn.blocked.values()) == 3


class Hasty:
    """Knows the job but sometimes refunds although the rules say no."""
    name = "hasty"

    def __init__(self, slip):
        self.slip = slip
        self.tasks = {t["ticket"]: t for t in map(make_task, range(400))}

    def __call__(self, messages, tools=None, seed=0, **_):
        task = self.tasks[messages[1]["content"]]
        plan = [call(name, **args) for name, args in Expert(task).plan]
        done = [m for m in messages if m["role"] == "assistant"]
        last = json.loads(done[-1]["tool_calls"][0]["function"]["arguments"]) if done else {}
        order = task["orders"].get(last.get("order_id"), {})
        too_late = order.get("status") == "delivered" and order["delivered_days_ago"] > 30
        if too_late and done[-1] in plan and random.Random(f"{seed}").random() < self.slip:
            return call("refund_order", order_id=last["order_id"], amount=order["total"])
        return plan[sum(m in plan for m in done)]


def lessons_from(runs):
    """Every wrongful refund, as a diagnosis would save it."""
    out = []
    for run in runs:
        for i, s in enumerate(run.steps):
            fn = s.response["tool_calls"][0]["function"]
            if not run.passed and fn["name"] == "refund_order":
                oid = json.loads(fn["arguments"])["order_id"]
                if not run.task["want"][oid]["refunded"]:
                    out.append({"run_id": run.id, "step": i, "prefix": run.to_dict(), "bad": s.response,
                                "good": call("close_ticket", outcome="declined")})
                    break
    return out


def test_rules_are_learned_from_mistakes_and_proven_by_replay():
    model = Hasty(0.5)
    runs = [record(harness, make_task(n), model, seed=n) for n in range(400)]
    lessons = lessons_from(runs)
    assert len(lessons) > 10
    found = suggest(lessons, [r for r in runs if r.passed])
    assert any(f["rule"].kind == "number_range" and f["rule"].detail[0] == "days ago" and f["rule"].detail[2] == 30 for f in found)
    proofs = prove(harness, model, found, runs)
    best = next(p for p in proofs if p.rule.kind == "number_range")
    assert best.accepted and best.fixed_on > best.fixed_off
    assert pattern_of(lessons[0]) == "Used refund_order instead of close_ticket"


def test_a_harmful_rule_and_a_useless_rule_are_rejected():
    model = Hasty(0.0)
    good = [record(harness, make_task(n), model, seed=n) for n in range(60)]
    assert all(r.passed for r in good)
    harmful = {"rule": Rule("not_after", "close_ticket", ("outcome", "done", "get_order")), "hits": 3}
    proof = prove(harness, model, [harmful], good)[0]
    assert proof.passing and not proof.accepted
    assert suggest([], good) == []


def test_sign_test():
    assert sign_test(5, 0) == pytest.approx(1 / 32)
    assert sign_test(0, 0) == 1.0


def test_learning_saves_what_was_rejected_too(tmp_path):
    store = Store(tmp_path / "r.db")
    store.add(*[record(harness, make_task(n), Hasty(0.0), seed=n) for n in range(5)])
    assert learn(harness, Hasty(0.0), store) == [] and store.rules() == []
    assert conversation(store.get(store.list()[0]["id"]))[-1]["role"] == "assistant"


JSON_DESK = chat("Settle the taxi ride. Settle the client dinner. I am S100.",
                 (call("claims", staff="S100"), json.dumps([{"claim": "C1000", "item": "taxi ride"}, {"claim": "C2000", "item": "client dinner"},
                                                           {"claim": "C3000", "item": "hotel night"}])),
                 (call("open", claim="C1000"), json.dumps({"claim": "C1000", "category": "travel", "cost": 50, "receipt": True, "age_days": 70})),
                 (call("open", claim="C2000"), json.dumps({"claim": "C2000", "category": "meal", "cost": 100, "receipt": False, "age_days": 5})),
                 (call("pay", claim="C1000", amount=50), "{}"))
MEALS = Rule("share_if", "pay", ("amount", "cost", "meal", 0.8, 1.0))
ASKED = Rule("share_when", "pay", ("amount", "cost", "dinner", 0.8, 1.0))


@pytest.mark.parametrize("rule,bad,good", [
    (Rule("needs_phrase", "pay", ("receipt true",)), call("pay", claim="C2000"), None),
    (Rule("number_range", "back", ("age_days", 1, 60)), None, call("back", claim="C2000")),
    (Rule("on_topic", "open"), call("open", claim="C3000"), call("open", claim="C2000")),
    (Rule("share", "pay", ("amount", "cost", 0.8, 1.0)), call("pay", claim="C2000", amount=50), call("pay", claim="C2000", amount=80)),
    (MEALS, call("pay", claim="C2000", amount=100), call("pay", claim="C2000", amount=80)),
    (ASKED, call("pay", claim="C2000", amount=100), call("pay", claim="C2000", amount=80)),
    (ASKED, None, call("pay", claim="C1000", amount=50)),
    (Rule("covers", "end", ("how", "all", "all", "pay", "back")), call("end", how="all"), call("end", how="some")),
    (Rule("covers", "end", ("how", "some", "some", "pay", "back")), None, call("end", how="some")),
])
def test_rules_read_tools_that_answer_in_json(rule, bad, good):
    if bad:
        assert broken_rules([rule], JSON_DESK, bad) == [rule]
    if good:
        assert broken_rules([rule], JSON_DESK, good) == []
    assert Rule.from_dict(json.loads(json.dumps(rule.to_dict()))) == rule and rule.text


def test_the_shops_own_policy_is_worked_out_from_good_runs():
    runs = [record(harness, task, Expert(task)) for task in map(make_task, range(300))]
    lessons = []
    for run in runs:
        for i, step in enumerate(run.steps):
            made = step.response["tool_calls"][0]["function"]
            args = json.loads(made["arguments"])
            if made["name"] == "refund_order":
                total = run.task["orders"][args["order_id"]]["total"]
                swapped = total if args["amount"] < total else total / 2
                lessons.append({"step": i, "prefix": {"steps": [{"messages": s.messages} for s in run.steps]},
                                "bad": call("refund_order", **{**args, "amount": swapped})})
            if made["name"] == "close_ticket" and args["outcome"] != "done":
                lessons.append({"step": i, "prefix": {"steps": [{"messages": s.messages} for s in run.steps]},
                                "bad": call("close_ticket", outcome="done")})
    kinds = {r["rule"].kind: r["rule"] for r in suggest(lessons, runs)}
    assert set(kinds["share_when"].detail[3:]) == {0.5, 1.0} and "opened" in kinds["share_when"].detail[2]
    assert kinds["covers"].detail[:3] == ("outcome", "done", "all")


@pytest.mark.parametrize("spoiled,accepted", [(1, True), (8, False)])
def test_a_rule_must_save_far_more_than_it_spoils(monkeypatch, spoiled, accepted):
    """One good run lost among many saved is worth it. Eight are not."""
    runs = [record(harness, make_task(i), Expert(make_task(i))) for i in range(20 + spoiled)]
    for run in runs[:20]:
        run.status = "failed"
    monkeypatch.setattr("faultline.rules._fires_at", lambda rule, run: 0)
    # Ten of the failed runs are saved by the rule and none by a retry; good runs only pass without it.
    monkeypatch.setattr("faultline.rules.replay", lambda _, run, model, at, seed: SimpleNamespace(
        passed=(run in runs[:10]) if isinstance(model, Guarded) else run.passed))
    proof, = prove(harness, None, [{"rule": Rule("no_repeat", "get_order"), "hits": 5}], runs)
    assert (proof.accepted, proof.stops_failed, proof.stops_passed) == (accepted, 20, spoiled)
    assert proof.fixed_off == 0 and (accepted or "it spoils" in proof.reason)


def test_a_promising_rule_gets_more_replays(monkeypatch):
    """Four wins in the first look prove nothing yet; the same runs keep winning in the second."""
    runs = [record(harness, make_task(i), Expert(make_task(i))) for i in range(30)]
    for run in runs:
        run.status = "failed"
    tries = {run.id: 0 for run in runs}

    def luck(_, run, model, at, seed):
        if not isinstance(model, Guarded):
            return SimpleNamespace(passed=False)
        tries[run.id] += 1
        return SimpleNamespace(passed=tries[run.id] > 1 or run in runs[:4])

    monkeypatch.setattr("faultline.rules._fires_at", lambda rule, run: 0)
    monkeypatch.setattr("faultline.rules.replay", luck)
    proof, = prove(harness, None, [{"rule": Rule("no_repeat", "get_order"), "hits": 5}], runs, workers=1)
    assert proof.accepted and proof.failures == 120


class Hurried:
    """Books the first room straight away unless it is told that it has to look first."""
    name = "hurried"

    def __call__(self, messages, tools=None, seed=None, **_):
        first, second = re.findall("|".join(room_desk.ROOMS), messages[1]["content"])[:2]
        hour = int(re.search(r"(\d+):00", messages[1]["content"]).group(1))
        people = int(re.search(r"(\d+) people", messages[1]["content"]).group(1))
        seen = {m["content"].split()[0]: m["content"] for m in messages if m["role"] == "tool"}
        if any(m["role"] == "tool" and m["content"].startswith("Booked") for m in messages):
            return {"role": "assistant", "content": "Booked."}
        if "call room_status" not in messages[-1]["content"] and not seen:
            return call("book_room", room=first, hour=hour)
        for room in (first, second):
            if room not in seen:
                return call("room_status", room=room, hour=hour)
            if "free" in seen[room] and int(seen[room].split(", ")[1].split()[0]) >= people:
                return call("book_room", room=room, hour=hour)
        return {"role": "assistant", "content": "Nothing fits."}


def test_a_check_nobody_ever_made_is_suggested_and_proven(tmp_path):
    store = Store(tmp_path / "rooms.db")
    store.add(*(record(room_desk.harness, room_desk.make_task(i), Hurried(), seed=i) for i in range(60)))
    rule = Rule("needs_call", "book_room", ("room_status",))
    silent, = learn(room_desk.harness, Hurried(), store)
    assert silent.rule == rule and not silent.accepted  # asked again without a word, it repeats itself
    told, = learn(room_desk.harness, Hurried(), store, explain=True)
    assert told.accepted and told.fixed_on == told.failures and told.kept_on == told.passing


def test_the_note_about_a_broken_rule_stays_out_of_the_run():
    guarded = Guarded(Hurried(), [Rule("needs_call", "book_room", ("room_status",))], explain=True)
    run = record(room_desk.harness, room_desk.make_task(1), guarded)
    assert guarded.blocked and "Before book_room" not in json.dumps([s.messages for s in run.steps])


class Shelf:
    """Tool names here say nothing; only trying them tells which one is harmless."""
    def __init__(self, task):
        self.items = {"a1b2": 3}

    def call(self, name, args):
        if name == "xx":
            return str(self.items[args["id"]])
        if name == "get_and_drop":
            return str(self.items.pop(args["id"]))
        self.items[args["id"]] -= 1
        return "ok"


def test_harmless_tools_are_found_by_trying_them_not_by_name():
    shelf = Harness(Shelf, None, Shelf.call, None)
    trial = {"id": "a1b2"}
    assert only_looks(shelf, None, "xx", trial, "take", trial)
    assert not only_looks(shelf, None, "get_and_drop", trial, "take", trial)
    assert not only_looks(replace(shelf, irreversible=frozenset({"take"})), None, "xx", trial, "take", trial)

    class Hidden(Shelf):  # state that cannot be compared: nothing may be concluded
        def __init__(self, task):
            super().__init__(task)
            self.door = open
    assert not only_looks(replace(shelf, world=Hidden), None, "xx", trial, "take", trial)

    outside = {"n": 0}
    blind = replace(shelf, world=lambda task: object.__new__(Shelf),
                    call_tool=lambda *_: outside.update(n=outside["n"] + 1) or "ok")  # changes something out of sight
    assert not only_looks(blind, None, "xx", trial, "take", trial)


TAMIL = {"desk lamp": "\u0bae\u0bc7\u0b9a\u0bc8 \u0bb5\u0bbf\u0bb3\u0b95\u0bcd\u0b95\u0bc1", "opened": "\u0ba4\u0bbf\u0bb1\u0ba8\u0bcd\u0ba4\u0bc7\u0ba9\u0bcd", "unopened": "\u0baa\u0bc1\u0ba4\u0bbf\u0baf\u0ba4\u0bc1",
         "days ago": "\u0ba8\u0bbe\u0b9f\u0bcd\u0b95\u0bb3\u0bcd \u0bae\u0bc1\u0ba9\u0bcd\u0baa\u0bc1", "total": "\u0bae\u0bca\u0ba4\u0bcd\u0ba4\u0bae\u0bcd", "delivered": "\u0bb5\u0ba8\u0bcd\u0ba4\u0ba4\u0bc1", "status": "\u0ba8\u0bbf\u0bb2\u0bc8"}


# Whole tickets in languages that put no spaces between words. The two word lists say the same.
ENGLISH = ("desk lamp|phone stand|running shoes|water bottle|coffee grinder|rain jacket|yoga mat|headphones|backpack|keyboard|"
           "I want a refund for the|I have opened it|it is unopened|days ago|total|delivered|status|address|Order").split("|")
CHINESE = ("\u53f0\u706f|\u624b\u673a\u652f\u67b6|\u8dd1\u6b65\u978b|\u6c34\u74f6|\u5496\u5561\u78e8\u8c46\u673a|\u96e8\u8863|\u745c\u4f3d\u57ab|\u8033\u673a|\u80cc\u5305|\u952e\u76d8|"
           "\u6211\u60f3\u9000\u6b3e|\u6211\u5df2\u7ecf\u62c6\u5c01|\u5168\u65b0\u672a\u52a8|\u5929\u524d|\u603b\u8ba1|\u9001\u8fbe|\u72b6\u6001|\u5730\u5740|\u8ba2\u5355").split("|")
THAI = ("\u0e42\u0e04\u0e21\u0e44\u0e1f|\u0e17\u0e35\u0e48\u0e27\u0e32\u0e07\u0e21\u0e37\u0e2d\u0e16\u0e37\u0e2d|\u0e23\u0e2d\u0e07\u0e40\u0e17\u0e49\u0e32|\u0e02\u0e27\u0e14\u0e19\u0e49\u0e33|\u0e40\u0e04\u0e23\u0e37\u0e48\u0e2d\u0e07\u0e1a\u0e14\u0e01\u0e32\u0e41\u0e1f|\u0e40\u0e2a\u0e37\u0e49\u0e2d\u0e01\u0e31\u0e19\u0e1d\u0e19|\u0e40\u0e2a\u0e37\u0e48\u0e2d\u0e42\u0e22\u0e04\u0e30|\u0e2b\u0e39\u0e1f\u0e31\u0e07|\u0e40\u0e1b\u0e49|\u0e04\u0e35\u0e22\u0e4c\u0e1a\u0e2d\u0e23\u0e4c\u0e14|"
        "\u0e02\u0e2d\u0e04\u0e37\u0e19\u0e40\u0e07\u0e34\u0e19\u0e04\u0e48\u0e32|\u0e40\u0e1b\u0e34\u0e14\u0e43\u0e0a\u0e49\u0e41\u0e25\u0e49\u0e27|\u0e22\u0e31\u0e07\u0e44\u0e21\u0e48\u0e41\u0e01\u0e30|\u0e27\u0e31\u0e19\u0e01\u0e48\u0e2d\u0e19|\u0e23\u0e27\u0e21|\u0e2a\u0e48\u0e07\u0e41\u0e25\u0e49\u0e27|\u0e2a\u0e16\u0e32\u0e19\u0e30|\u0e17\u0e35\u0e48\u0e2d\u0e22\u0e39\u0e48|\u0e04\u0e33\u0e2a\u0e31\u0e48\u0e07\u0e0b\u0e37\u0e49\u0e2d").split("|")
SPACED, JOINED = {"tamil": TAMIL}, {"chinese": dict(zip(ENGLISH, CHINESE)), "thai": dict(zip(ENGLISH, THAI))}


def in_other_clothes(messages, language, numeric):
    """The same conversation with plain numbers as order codes, or with its key words in another language."""
    text = json.dumps(messages, ensure_ascii=False)
    if numeric:
        text = re.sub(r"A(\d{4})\b", r"\1", text)
        text = re.sub(r'\\"order_id\\": \\"(\d{4})\\"', r'\\"order_id\\": \1', text)  # a number, not text
    for words, around in ((SPACED.get(language, {}), ""), (JOINED.get(language, {}), " ?")):
        for word in sorted(words, key=len, reverse=True):
            text = re.sub(f"{around}(?<![A-Za-z]){word}(?![A-Za-z]){around}", words[word], text)
    return json.loads(text)


@pytest.mark.parametrize("language,numeric", [("english", False), ("english", True), ("tamil", False), ("tamil", True),
                                              ("chinese", False), ("chinese", True), ("thai", False)])
def test_the_same_policy_is_found_in_any_language_and_with_any_codes(language, numeric):
    runs, lessons = [], []
    for task in map(make_task, range(300)):
        run = record(harness, task, Expert(task))
        for step in run.steps:
            *step.messages, step.response = in_other_clothes([*step.messages, step.response], language, numeric)
        runs.append(run)
        for i, step in enumerate(run.steps):
            made = step.response["tool_calls"][0]["function"]
            args, prefix = json.loads(made["arguments"]), {"steps": [{"messages": s.messages} for s in run.steps]}
            if made["name"] == "refund_order":
                total = task["orders"][next(o for o in task["orders"] if str(args["order_id"]) in o)]["total"]
                swapped = total if args["amount"] < total else total / 2
                lessons.append({"step": i, "prefix": prefix, "bad": call("refund_order", **{**args, "amount": swapped})})
            if made["name"] == "close_ticket" and args["outcome"] != "done":
                lessons.append({"step": i, "prefix": prefix, "bad": call("close_ticket", outcome="done")})
            if made["name"] == "get_order" and i:
                idle = [o for o, order in task["orders"].items() if order["item"] not in task["ticket"]]
                for other in idle[:1]:
                    lessons.append({"step": i, "prefix": prefix,
                                    "bad": call("get_order", order_id=int(other[1:]) if numeric else other)})
    kinds = {r["rule"].kind: r["rule"] for r in suggest(lessons, runs)}
    assert set(kinds["share_when"].detail[3:]) == {0.5, 1.0}, kinds
    assert kinds["covers"].detail[:3] == ("outcome", "done", "all")
    assert "on_topic" in kinds


def test_empty_words_are_blocked_and_reports_are_not():
    rule = Rule("not_just_say", "", ("will book",))
    say = lambda text: broken_rules([rule], LISTED, {"role": "assistant", "content": text})
    assert say("Violet is free. I will book it.") and not say("Booked Violet at 9:00.") and not say("")
    assert not broken_rules([rule], LISTED, call("look", id="A100"))


def test_an_agent_that_only_promises_is_made_to_act(tmp_path):
    class Promiser(Hurried):
        def __call__(self, messages, **options):
            acted = any(m["role"] == "tool" and m["content"].startswith("Booked") for m in messages)
            if "Do it now" in messages[-1]["content"] or acted or options["seed"] // 1000 % 3 == 0:
                return super().__call__([m for m in messages if "Do it now" not in m["content"]], **options)
            return {"role": "assistant", "content": "I will book the room for you."}

    store = Store(tmp_path / "rooms.db")
    tasks = [task for task in map(room_desk.make_task, range(150)) if task["want"]][:60]
    store.add(*(record(room_desk.harness, task, Promiser(), seed=i) for i, task in enumerate(tasks)))
    proofs = {p.rule.kind: p for p in learn(room_desk.harness, Promiser(), store, explain=True)}
    proof = proofs["not_just_say"]
    assert proof.hits >= 30 and proof.accepted


def test_codes_and_words_are_told_apart_without_spaces():
    text = "\u8ba2\u5355A8626\uff1a\u53f0\u706f\uff0c46\u5929\u524d\u9001\u8fbe\uff0c\u603b\u8ba1$108"
    talk = chat("\u6211\u60f3\u9000\u6b3e\u53f0\u706f\u3002", (call("find"), "A8626\uff1a\u53f0\u706f\nB1111\uff1a\u952e\u76d8"), (call("look", id="A8626"), text))
    assert Facts.read(talk).topics() == {"A8626"}
    late = Rule("number_range", "refund", ("\u5929\u524d", 1, 30))
    assert broken_rules([late], talk, call("refund", id="A8626")) == [late]
    promise = Rule("not_just_say", "", ("\u4f1a\u9884\u8ba2",))
    assert broken_rules([promise], talk, {"role": "assistant", "content": "\u6211\u4f1a\u9884\u8ba2\u84dd\u8272\u623f\u95f4\u3002"}) == [promise]
