"""A program that sees the time can be replayed, and a date that belongs to the task still counts."""
import json
import sys
import time
from datetime import datetime, timedelta

import pytest

from faultline import ReplayDrift, record, replay
from faultline.clock import without_now
from faultline.program import Program

NOW = datetime(2026, 12, 31, 15, 20, 11)
AGENT = '''
import json, os, sys, time, urllib.request
open("notes.txt", "w").write("x")
said = [f"{time.strftime('%b %e %H:%M', time.localtime(os.stat('notes.txt').st_mtime))} notes.txt", time.strftime("%Y-%m-%dT%H:%M:%S"), str(time.time()), open("when.txt").read()]
for text in said:
    ask = urllib.request.Request(os.environ["OPENAI_BASE_URL"] + "/chat/completions", json.dumps({"model": "m", "messages": [{"role": "user", "content": text}]}).encode(), {"Content-Type": "application/json"})
    answer = json.load(urllib.request.urlopen(ask))["choices"][0]["message"]["content"]
print(answer)
'''


@pytest.mark.parametrize("text", ["-rw-r--r-- 1 root root 9 Dec 31 15:20 a.py", "2026-12-31T15:20:11Z", "2026-12-31 15:20:11.532", "at 15:20:09",
                                  "Thu Dec 31 15:20:11 UTC 2026", str(NOW.timestamp()), "on 2026-12-31"])
def test_the_present_is_recognized(text):
    assert "~now~" in without_now(text, NOW.timestamp() - 60, NOW.timestamp() + 60)


@pytest.mark.parametrize("text", ["Dec 30 15:20", "2026-12-30", "2025-12-31T15:20:11", "15:24", "99:99", "order 1500000000", "ratio 3:20", "v1.15:20:3"])
def test_other_dates_and_numbers_stay(text):
    assert without_now([{"a": text}], NOW.timestamp() - 60, NOW.timestamp() + 60) == [{"a": text}]


def test_a_program_that_sees_the_time_is_replayed(tmp_path):
    (tmp_path / "agent.py").write_text(AGENT)
    (tmp_path / "when.txt").write_text("delivered 2026-11-02")
    agent = Program(f"{sys.executable} agent.py", str(tmp_path))
    run = record(agent, {"answer": "fine"}, lambda *a, **k: {"role": "assistant", "content": "fine"})
    assert run.passed, run.reason
    past = json.loads(json.dumps(run.to_dict()).replace(datetime.now().strftime("%Y-%m-%dT"), (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%dT")))
    time.sleep(1.1)
    assert replay(agent, run, None, 4).passed
    old = type(run).from_dict(past)
    with pytest.raises(ReplayDrift):  # that text names a moment when it was not recorded
        replay(agent, old, None, 4)
    (tmp_path / "when.txt").write_text("delivered 2026-11-03")
    with pytest.raises(ReplayDrift):
        replay(agent, run, None, 4)
