"""Long random sessions in which the program is stopped at any write, or a provider goes away.

Whatever happens, after a restart the evidence must check out, and nobody who withdrew may
be behind the model in use.
"""

import random

import pytest
from consenttrace import bundle, verify
from consenttrace.consent import ConsentError
from consenttrace.coordinator import Offline, TrainingError
from consenttrace.provider import ProviderError
from consenttrace.rights import RightsError
from consenttrace.scenario import DAY, NotPossible, Run
from consenttrace.server import Dashboard
from consenttrace.store import Store

REFUSALS = (NotPossible, TrainingError, RightsError, ConsentError, ProviderError, Offline)


class PowerCut(BaseException):
    pass


def steps_of(run, clock, rng):
    def someone():
        return rng.choice(rng.choice(run.providers).consent_ids())
    values = {"age": 50, "sex": "F", "kappa": 1.2, "lambda": 1.4, "mgus": 0, "death": 1}
    return {
        "enrol": lambda: run.enrol(run.providers[0].name, "ta", True, values, "Meena Iyer",
                                   "creatinine 1.1", True, rng.choice([None, 2]), rng.random() < 0.8),
        "withdraw": lambda: run.withdraw([someone(), someone()]),
        "erase": lambda: run.request("erasure", someone()),
        "renew": lambda: run.renew(someone(), "hi", rng.choice([None, 2]), rng.random() < 0.6),
        "correct": lambda: run.request("correction", someone(), changes={"age": rng.randint(20, 90)}),
        "rebuild": run.rebuild, "everyone": lambda: run.rebuild(everyone=True),
        "wait": lambda: setattr(clock, "now", clock.now + rng.choice([60, DAY, 40 * DAY, 200 * DAY])),
        "housekeep": run.housekeep}


@pytest.mark.parametrize("seed", range(6))
def test_power_cuts_never_break_the_promises(make_run, monkeypatch, seed):
    rng = random.Random(seed)
    run = make_run(people=300)
    clock, folder, write = run.test_clock, run.folder.parent, Store.put_many
    told = run.systems.add("Hospital")["id"]
    asked = set()
    for _ in range(14):
        name = rng.choice(["enrol", "withdraw", "withdraw", "erase", "renew", "correct", "rebuild",
                           "rebuild", "everyone", "wait", "housekeep"])
        left = [rng.randint(1, 30)]

        def cut(store, *args):
            left[0] -= 1
            if left[0] == 0:
                raise PowerCut
            return write(store, *args)

        monkeypatch.setattr(Store, "put_many", cut)
        try:
            steps_of(run, clock, rng)[name]()
        except REFUSALS:
            pass
        except PowerCut:
            monkeypatch.setattr(Store, "put_many", write)
            run.close()
            run = Run(folder, "health", clock)
        monkeypatch.setattr(Store, "put_many", write)
        run.housekeep()
        run.coordinator.react()
        report = verify.check(bundle.audit_bundle(run), bundle.trust_file(run))
        assert report.ok, (name, [p for c in report.checks for p in c["problems"]][:3])
        gone = set(run.manager.withdrawn_ids())
        assert asked <= gone  # a withdrawal is never lost again
        asked = gone
        Dashboard({"health": run}).state("health")
    heard = {e["consentId"] for e in run.systems.store.all("event").values()
             if e["system"] == told and e["kind"] == "withdrawn"}
    since = {c for c in run.manager.withdrawn_ids()
             if run.manager.revoked_at(c) > run.coordinator.contract["createdAt"] + 100}
    joined = {c for p in run.providers for c in p.consent_ids()}
    assert since & joined <= heard
    run.close()


def test_a_project_where_every_consent_has_ended(make_run):
    run = make_run()
    run.test_clock.now += 400 * DAY
    run.housekeep()
    assert sum(p.summary(run.manager.latest()[1])["inUse"] for p in run.providers) == 0
    run.rebuild()
    Dashboard({"health": run}).state("health")
    assert verify.check(bundle.audit_bundle(run), bundle.trust_file(run)).ok


def test_an_old_half_written_withdrawal_is_repaired(make_run):
    """Earlier versions could save the withdrawal bits and stop before signing the list."""
    run = make_run()
    who = run.providers[0].consent_ids()[0]
    index = run.manager.artefacts([who])[who]["statusIndex"]
    run.manager._bits[index // 8] |= 1 << (7 - index % 8)
    run.manager.store.put("list", "current", run.manager._bits.hex())
    clock, folder = run.test_clock, run.folder.parent
    run.close()
    again = Run(folder, "health", clock)
    try:
        again.housekeep()
        assert again.manager.revoked_at(who)
        assert again.providers[0].custody(again.manager.history(who)[0]["principal"]["ref"])["state"] == "sealed"
        assert verify.check(bundle.audit_bundle(again), bundle.trust_file(again)).ok
    finally:
        again.close()
