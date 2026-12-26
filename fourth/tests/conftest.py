import copy
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from consenttrace import bundle, demo_data  # noqa: E402
from consenttrace.scenario import Run  # noqa: E402

SMALL = {"training": {"shards": 2, "rounds": 6}, "privacy": {"epsilonCap": 6.0}}


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        self.now += 0.01
        return self.now


@pytest.fixture
def make_run(tmp_path, monkeypatch):
    """A small complete run on generated rows, so tests need no download."""
    monkeypatch.setitem(sys.modules, "rdatasets", None)
    made = []

    def make(name="run", people=500, scenario="health", overrides=None, train=True):
        clock = Clock()
        run = Run(tmp_path / name, scenario, clock)
        run.test_clock = clock
        run.set_up(people, {**SMALL, **(overrides or {})})
        if train:
            run.coordinator.train()
            run.coordinator.synthesise()
            run.coordinator.release()
        made.append(run)
        return run

    yield make
    for run in made:
        run.close()


@pytest.fixture
def evidence(make_run):
    run = make_run()
    return run, copy.deepcopy(bundle.audit_bundle(run)), \
        bundle.trust_file(run)


def someone_trained(run, shard=0):
    """A (provider, unit, consent id) in the current model, of someone who set no limits."""
    for round_no, entry in sorted(run.coordinator.lineage()[shard].items()):
        for provider in run.providers:
            leaves = provider.leaves(f"{shard}/{round_no}/{entry['gen']}")
            for leaf in leaves:
                allowed = run.manager.history(leaf["consentId"])[-1]["permission"]
                if "synthetic" in allowed["uses"] and not allowed["maxUses"]:
                    return provider, leaf["unit"], leaf["consentId"]
    raise AssertionError("nobody was trained on")


__all__ = ["demo_data", "someone_trained"]
