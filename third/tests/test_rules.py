import json
import random

import pytest

from bench.expert import Expert
from examples.shop_desk import harness, make_task
from faultline import Guarded, Rule, Store, record
from faultline.rules import Facts, broken_rules, conversation, learn, pattern_of, prove, sign_test, suggest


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
