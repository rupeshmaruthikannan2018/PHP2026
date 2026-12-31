"""Rules get into use only by proof on unseen tasks and somebody's word, and tasks set aside stay aside."""
import json
import time

import pytest

from faultline import Guarded, Store, compare, demo, diagnose, record, rulebook
from faultline.cli import main
from faultline.datasets import TEST, LockedTask, add, locked, part, read
from faultline.lessons import make_lesson
from faultline.rules import learn
from faultline.trace import mark

UNSEEN = [demo.make_task(n) for n in range(1000, 1060)]


@pytest.fixture(scope="module")
def learned(tmp_path_factory):
    store = Store(tmp_path_factory.mktemp("book") / "x.db")
    for n in range(150):
        run = record(demo.harness, demo.make_task(n), demo.model, seed=n)
        store.add(run)
        if not run.passed:
            found = diagnose(demo.harness, run, demo.model)
            store.save_diagnosis(found)
            if found.confirmed:
                store.save_lesson(make_lesson(run, found.proof))
    learn(demo.harness, demo.model, store)
    return store


@pytest.fixture
def store(learned, tmp_path):
    copy = Store(tmp_path / "copy.db")
    learned._db.backup(copy._db)
    return copy


def trial(store, number, tasks=UNSEEN, model="stand-in"):
    book = rulebook.get(store, number)
    result = compare((demo.harness, demo.model), (demo.harness, Guarded(demo.model, rulebook.rules_of(book))), tasks)
    return rulebook.tried(store, number, model, result.to_dict(), "unseen")


def test_learning_only_proposes(store):
    [book] = store.rulebooks()
    assert book["state"] == "proposed" and len(rulebook.rules_of(book)) >= 1 and book["tools"]
    with pytest.raises(rulebook.NotFit, match="no rules are approved"):
        rulebook.in_use(store, "stand-in")
    with pytest.raises(rulebook.NotFit, match="has not been shown to help on tasks it was not learned from"):
        rulebook.approve(store, book["number"])
    assert rulebook.fresh(book, [demo.make_task(3), *UNSEEN]) == UNSEEN


def test_from_trial_to_use_and_back(store):
    [first] = store.rulebooks()
    assert rulebook.helped(trial(store, first["number"])["trials"][0])
    rulebook.approve(store, first["number"])
    assert rulebook.in_use(store, "stand-in")["number"] == first["number"]
    with pytest.raises(rulebook.NotFit, match="shown to help stand-in, not another"):
        rulebook.in_use(store, "another")
    second = store.save_rulebook({**first, "trials": []})
    rulebook.approve(store, second, anyway="a bug in the shop needs it today")
    assert [b["state"] for b in store.rulebooks()] == ["approved", "replaced"]
    assert "a bug in the shop" in store.rulebook(second)["history"][-1][1]
    taken, back = rulebook.undo(store)
    assert (taken["number"], back["number"]) == (second, first["number"])
    assert rulebook.in_use(store, "stand-in")["number"] == first["number"]
    rulebook.undo(store)
    assert store.approved_rulebook() is None


def test_rules_that_do_not_help_are_not_approved(store):
    [book] = store.rulebooks()
    easy = [t for t in UNSEEN if record(demo.harness, t, demo.model, seed=UNSEEN.index(t)).passed][:3]
    assert not rulebook.helped(trial(store, book["number"], easy)["trials"][0])
    with pytest.raises(rulebook.NotFit, match="do not show that it helps"):
        rulebook.approve(store, book["number"])


def test_an_approval_runs_out(store):
    number = store.rulebooks()[0]["number"]
    trial(store, number)
    book = rulebook.approve(store, number)
    store.save_rulebook({**book, "until": time.time() - 1}, number)
    with pytest.raises(rulebook.NotFit, match="has run out"):
        rulebook.in_use(store, "stand-in")
    with pytest.raises(rulebook.NotFit, match="try version"):
        rulebook.renew(store, number)
    trial(store, number)
    rulebook.renew(store, number)
    assert rulebook.in_use(store, "stand-in")["number"] == number


def test_a_changed_tool_is_noticed(store):
    book, seen = store.rulebooks()[0], []
    tools = next(s.tools for s in store.get(store.list(limit=1)[0]["id"]).steps)
    assert rulebook.changed_tools(book, tools) == []
    other = json.loads(json.dumps(tools))
    other[0]["function"]["description"] = "something else"
    assert rulebook.changed_tools(book, other) == [other[0]["function"]["name"]]
    guard = Guarded(lambda *_, **__: {"role": "assistant", "content": "x"}, [], look=seen.append)
    guard([], tools=other)
    guard([], tools=other)
    assert seen == [other]  # looked at once, not for every call


def test_spoiled_runs_are_named(store):
    proofs = store.rulebooks()[0]["proofs"]
    assert all(isinstance(p["spoiled"], list) and len(p["spoiled"]) <= p["passing"] for p in proofs)


# --- datasets

def test_versions_and_a_part_that_never_changes(tmp_path):
    store = Store(tmp_path / "x.db")
    tasks = [{"n": i} for i in range(200)]
    assert add(store, "refunds", tasks[:100])["version"] == 1
    assert add(store, "refunds", tasks[:50]) == {"version": 1, "tasks": 100, "added": 0, "removed": 0, "test": sum(part(t) == TEST for t in tasks[:100])}
    assert add(store, "refunds", tasks)["added"] == 100
    now, _ = read(store, "refunds")
    then, which = read(store, "refunds@1")
    assert which == "refunds, version 1, develop part" and set(map(mark, then)) < set(map(mark, now))
    test, _ = read(store, "refunds:test", for_test=True)
    assert 40 <= len(test) <= 80 and len(test) + len(now) == 200 and not {mark(t) for t in test} & {mark(t) for t in now}
    with pytest.raises(LockedTask):
        read(store, "refunds:test")
    assert store.datasets() == [{"name": "refunds", "version": 2, "uses": 1}]
    assert add(store, "refunds", tasks[:10], replace=True)["removed"] == 190
    assert len(locked(store)) == len(test)  # leaving a dataset does not make a task free to learn from
    for bad in ("refunds:tset", "refunds@x", "nothing"):
        with pytest.raises(ValueError):
            read(store, bad)


def test_nothing_is_learned_from_tasks_set_aside(store, capsys):
    everything = [r["task"] for r in store.list(limit=1000)]
    add(store, "all", everything)
    aside = locked(store)
    learn(demo.harness, demo.model, store)
    book = store.rulebooks()[0]
    assert aside and not aside & set(book["learned_from"])
    failed = next(r["id"] for r in store.list(status="failed", limit=1000) if mark(r["task"]) in aside)
    args = ["--db", store.path, "--harness", "faultline.demo:harness", "--model", "faultline.demo:model"]
    with pytest.raises(SystemExit, match="set aside for tests"):
        main(["diagnose", failed, *args])
    assert main(["record", "--tasks", "dataset:all:test", *args]) == 2
    assert "set aside" in capsys.readouterr().err


def test_the_way_on_the_command_line(store, capsys):
    args = ["--db", store.path, "--harness", "faultline.demo:harness", "--model", "faultline.demo:model"]
    tasks = ["--tasks", "faultline.demo:make_task"]
    assert main(["rulebook", "--db", store.path]) == 0
    assert "version 1: proposed" in capsys.readouterr().out
    assert main(["record", *args, *tasks, "--rules", "approved"]) == 2
    assert main(["rulebook", "approve", "1", "--db", store.path]) == 2
    with pytest.raises(SystemExit, match="no unseen tasks"):
        main(["rulebook", "try", "1", *args, *tasks, "--count", "20"])
    assert main(["rulebook", "try", "1", *args, *tasks, "--start", "2000", "--count", "60"]) == 0
    assert "The new version is better." in capsys.readouterr().out
    assert main(["rulebook", "approve", "1", "--db", store.path]) == 0
    assert main(["record", *args, *tasks, "--start", "3000", "--count", "30", "--rules", "approved"]) == 0
    assert main(["rulebook", "show", "1", "--db", store.path]) == 0
    assert "approved for 90 days" in capsys.readouterr().out
    assert main(["rulebook", "undo", "--db", store.path]) == 0
    assert main(["record", *args, *tasks, "--rules", "approved"]) == 2


def test_a_comparison_shows_every_pair_and_kind(tmp_path):
    from faultline.reports import by_scenario, comparison_markdown
    result = compare((demo.harness, demo.model), (demo.harness, demo.model), UNSEEN[:20])
    view = result.to_dict("nothing", scenario=lambda t: "even" if UNSEEN.index(t) % 2 == 0 else "odd")
    assert len(view["pairs"]) == 20 and view["difference"][0] == 0 and view["difference"][1] < 0 < view["difference"][2]
    rows = by_scenario(view)
    assert [r[0] for r in rows] == ["even", "odd"] and sum(r[1] for r in rows) == view["before"]["passed"] and sum(r[3] for r in rows) == 20
    assert "| even |" in comparison_markdown(view)
