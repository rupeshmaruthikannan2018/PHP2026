import json
import random
import time
from dataclasses import replace

import pytest

from faultline import Store, check_setup, compare
from faultline.cli import main
from tests.toy import TOOL, Walker, World, agent, harness

TASKS = [{"length": 4}] * 4


def test_a_good_setup_is_ready_and_priced():
    result = check_setup(harness, TASKS, Walker(0.3))
    assert result.ready and len(result.runs) == 4 and result.calls_per_failure == 120


def reads_the_clock(ctx, task):
    ctx.llm([{"role": "user", "content": f"it is {time.time_ns()}"}], tools=[TOOL])


class Changing(World):
    def __init__(self, task):
        super().__init__(task)
        self.start = random.random()


@pytest.mark.parametrize("change,words", [
    ({"agent": reads_the_clock}, "ctx.value"),
    ({"call_tool": lambda *_: str(random.random())}, "the tools answered differently"),
    ({"world": Changing}, "Two fresh sandboxes"),
    ({"agent": lambda ctx, task: "done"}, "never called ctx.llm"),
    ({"check": lambda *_: 1 / 0}, "success check crashed"),
])
def test_what_is_wrong_is_explained_once(change, words):
    result = check_setup(replace(harness, **change), TASKS, Walker())
    assert not result.ready and sum(words in p for p in result.problems) == 1, result.problems


def test_a_check_that_depends_on_something_else_is_noticed():
    flips = iter([True, False] * 50)
    result = check_setup(replace(harness, check=lambda *_: (next(flips), "")), TASKS, Walker())
    assert any("another verdict" in p for p in result.problems)


def test_runs_that_all_end_alike_are_pointed_out():
    assert "harder tasks" in check_setup(harness, TASKS, Walker()).notes[0]
    assert "easier tasks" in check_setup(harness, TASKS, Walker(1.0)).notes[0]


def test_compare_tells_better_worse_and_unclear_apart():
    tasks = [{"length": 5}] * 60
    good, poor = (harness, Walker(0.02)), (harness, Walker(0.3))
    assert compare(poor, good, tasks).verdict == "The new version is better."
    assert compare(good, poor, tasks).verdict == "The new version is worse."
    same = compare(good, good, tasks)
    assert (same.better, same.worse, same.p_value) == ([], [], 1.0) and "No clear difference" in same.verdict


def test_from_the_command_line(tmp_path, capsys, monkeypatch):
    (tmp_path / "t.jsonl").write_text("\n".join([json.dumps({"length": 5})] * 40), encoding="utf-8")
    (tmp_path / "versions.py").write_text("from tests.toy import Walker\ngood, poor = Walker(0.02), Walker(0.4)\n", encoding="utf-8")
    monkeypatch.syspath_prepend(tmp_path)
    common = ["--harness", "tests.toy:harness", "--tasks", str(tmp_path / "t.jsonl"), "--db", str(tmp_path / "x.db")]
    assert main(["check", *common, "--model", "versions:good"]) == 0
    assert main(["compare", *common, "--model", "versions:good", "--to-model", "versions:poor"]) == 1
    assert main(["compare", *common, "--model", "versions:poor", "--to-model", "versions:good"]) == 0
    assert len(Store(tmp_path / "x.db").list(limit=999)) == 160
    text = capsys.readouterr().out
    assert "Ready." in text and "The new version is worse." in text and "The new version is better." in text
    with pytest.raises(SystemExit, match="say what is new"):
        main(["compare", *common, "--model", "versions:good"])
