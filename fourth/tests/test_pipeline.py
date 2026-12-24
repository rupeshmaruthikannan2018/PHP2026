import numpy as np
import pytest
from conftest import someone_trained

from consenttrace import bundle, verify
from consenttrace.consent import ConsentError, refusal
from consenttrace.coordinator import TrainingError
from consenttrace.crypto import prf, uniform64
from consenttrace.privacy import epsilon


def audit(run):
    return verify.check(bundle.audit_bundle(run.coordinator, run.manager),
                        bundle.trust_file(run.coordinator, run.manager))


def failing(report):
    return [c["check"] for c in report.checks if c["problems"]]


def test_accountant_matches_googles_dp_accounting():
    # Values from dp_accounting.rdp.RdpAccountant with the same orders, delta 1e-5.
    for events, want in [([(0.1, 2, 60)], 2.0103574808), ([(0.1, 1.5, 60)], 3.0940437962),
                         ([(1, 2, 14)], 10.0516914800), ([(0.05, 1.2, 300)], 4.5883150581)]:
        assert epsilon(events, 1e-5) == pytest.approx(want, abs=1e-9)
        assert verify.epsilon(events, 1e-5) == pytest.approx(want, abs=1e-9)


@pytest.mark.parametrize("scenario", ["health", "finance"])
def test_clean_run_passes(make_run, scenario):
    run = make_run(scenario=scenario)
    report = audit(run)
    assert report.ok, failing(report)
    assert report.traced > 50 and run.coordinator.model()


def test_only_consenting_people_are_stored(make_run):
    run = make_run(train=False)
    for p in run.providers:
        intake = p.store.get("meta", "intake")
        assert intake["received"] == intake["admitted"] + sum(intake["refused"].values())
        assert {"no consent", "purpose", "expired"} & set(intake["refused"])
        head, bits = run.manager.latest()
        assert all(p._consent_refusal(a, bits, "federated") is None
                   for a in p.artefacts().values())


def test_nothing_identifying_is_on_disk_or_in_evidence(make_run, monkeypatch):
    from consenttrace import scenario
    people = []
    real = scenario.make_identity
    monkeypatch.setattr(scenario, "make_identity", lambda rng: people.append(real(rng)) or people[-1])
    run = make_run()
    disk = b"".join(f.read_bytes() for f in run.folder.iterdir())
    evidence = verify.canonical(bundle.audit_bundle(run.coordinator, run.manager))
    assert len(people) == 500
    for person in people:
        for field in ("aadhaar", "phone", "email", "address"):
            assert person[field].encode() not in disk + evidence


def test_consent_rules(make_run):
    run = make_run(train=False)
    c = run.coordinator.contract
    provider = run.providers[0]
    good = next(iter(provider.artefacts().values()))
    now = run.clock()
    assert refusal(good, c, provider.name, now) is None
    child = {**good, "principal": {**good["principal"], "adult": False}}
    assert refusal(child, c, provider.name, now) == "guardian"
    child["principal"]["guardian"] = {"ref": "g1"}
    assert refusal(child, c, provider.name, now) is None
    assert refusal({**good, "purpose": "CAREMGT"}, c, provider.name, now) == "purpose"
    assert refusal(good, c, run.providers[1].name, now) == "parties"
    assert refusal(good, c, provider.name, good["permission"]["expiresAt"]) == "expired"
    assert refusal({**good, "permission": {**good["permission"], "uses": ["federated"]}},
                   c, provider.name, now, "synthetic") == "use"


def test_forged_consent_is_refused(make_run):
    run = make_run(train=False)
    provider = run.providers[0]
    real = next(iter(provider.artefacts().values()))
    _, bits = run.manager.latest()
    assert provider._consent_refusal({**real, "consentId": "x"}, bits, "federated") == "bad signature"


def test_masks_cancel_and_hide(make_run):
    run = make_run(train=False)
    context = ["test"]
    values = [np.array([1.5, -2.25, 3.0]) * (i + 1) for i in range(3)]
    masked = [p._mask(v, context) for p, v in zip(run.providers, values)]
    scale = run.coordinator.contract["training"]["fixedPoint"]
    total = sum(np.frombuffer(m, dtype="<u8") for m in masked).astype(np.int64)
    assert np.allclose(total / scale, sum(values))
    alone = np.frombuffer(masked[0], dtype="<u8").astype(np.int64) / scale
    assert np.abs(alone).min() > 1e3


def test_revocation_blocks_then_remediation_clears(make_run):
    run = make_run()
    provider, unit, consent_id = someone_trained(run)
    run.manager.revoke([consent_id])
    assert failing(audit(run)) == ["Nothing in use today depends on a revoked consent"]
    assert list(run.coordinator.model()) == ["1"]  # even before anyone reacts
    with pytest.raises(TrainingError):
        run.coordinator.release()
    assert run.coordinator.react()[0] == 1 and not provider.holds(unit)
    assert audit(run).ok, failing(audit(run))
    assert run.coordinator.store.get("synthetic", "rows") is None
    report = run.coordinator.remediate()
    assert list(report["rebuilt"]) == ["0"]
    result = audit(run)
    assert result.ok, failing(result)
    assert list(run.coordinator.model()) == ["0", "1"]
    assert run.coordinator.store.get("synthetic", "rows")
    mine = bundle.personal_receipt(run.coordinator, run.manager, consent_id)
    assert mine["uses"] and not any(u["inCurrentModel"] for u in mine["uses"])
    checked = verify.check(mine, bundle.trust_file(run.coordinator, run.manager))
    assert checked.ok, failing(checked)


def test_rebuilt_model_equals_one_that_never_saw_the_person(make_run):
    """Replay the same randomness with the person absent from the start."""
    run = make_run()
    co = run.coordinator
    provider, unit, consent_id = someone_trained(run)
    run.manager.revoke([consent_id])
    co.remediate()
    rebuilt = co.weights(0, 6)
    # From scratch, over the data as it stands now, with the same generation at each round.
    weights = co.weights(0, 0)
    head, bits = run.manager.latest()
    for round_no, entry in sorted(co.lineage()[0].items()):
        payloads = {}
        for p in run.providers:
            data = p._load()
            draw = uniform64(prf(p._noise, "sample", co.contract["id"], 0, round_no, entry["gen"]),
                             len(data["units"]) + (p is provider and entry["gen"] == 0))
            if p is provider and entry["gen"] == 0:
                order = list(p.artefacts())  # draws are positional: drop the erased person's
                draw = np.delete(draw, order.index(unit))
            members = np.flatnonzero((data["shard"] == 0) & ~data["holdout"])
            threshold = np.uint64(int(co.contract["privacy"]["sampleRate"] * 2.0**64))
            batch = p._allowed(members[draw[members] < threshold], bits, "federated")
            from consenttrace.crypto import b64
            payloads[p.name] = b64(p._update(batch, 0, round_no, entry["gen"], weights))
        from consenttrace.coordinator import apply_update
        weights = apply_update(weights, co._sum(payloads).tolist(), co.contract["training"])
    assert weights == rebuilt


def test_noise_is_fresh_after_a_rebuild(make_run):
    """With reused noise, old minus new weights would expose the erased person."""
    run = make_run()
    provider, unit, consent_id = someone_trained(run)
    first = min(int(k.split("/")[1]) for k in provider.batches_of(unit) if k[0] == "0")
    before = run.coordinator.weights(0, first)
    run.manager.revoke([consent_id])
    run.coordinator.remediate()
    t, p = run.coordinator.contract["training"], run.coordinator.contract["privacy"]
    difference = (np.array(before) - run.coordinator.weights(0, first)) * t["lotSize"] / t["learningRate"]
    assert np.linalg.norm(difference) > 3 * p["clip"]
    gens = [e["gen"] for r, e in run.coordinator.lineage()[0].items() if r >= first]
    assert set(gens) == {1}


def test_a_step_cannot_run_twice(make_run):
    run = make_run()
    head, bits = run.manager.latest()
    with pytest.raises(Exception, match="twice"):
        run.providers[0].contribute(0, 1, 0, run.coordinator.weights(0, 0), head, bits)


def test_revocation_during_a_batch_discards_it(make_run):
    run = make_run(train=False)
    co, last = run.coordinator, run.providers[-1]
    real, state = last.contribute, {}

    def slow(*args):
        out = real(*args)
        if not state:
            state["done"] = True
            run.manager.revoke([next(iter(run.providers[0].artefacts().values()))["consentId"]])
        return out

    last.contribute = slow
    co.train()
    assert [e["type"] for e in co.log].count("Discard") == 1
    co.release() if not co.blockers() else co.remediate()
    assert audit(run).ok


def test_stale_and_rolled_back_lists_are_refused(make_run):
    run = make_run(train=False)
    old = run.manager.latest()
    run.manager.revoke([next(iter(run.providers[0].artefacts().values()))["consentId"]])
    run.providers[0]._check_head(*run.manager.latest())
    with pytest.raises(Exception, match="backwards"):
        run.providers[0]._check_head(*old)
    run.test_clock.now += 10_000
    with pytest.raises(ConsentError, match="stale"):
        run.providers[0]._check_head(*run.manager.latest())


def test_expired_consent_stops_new_batches_and_is_erased(make_run):
    run = make_run()
    run.test_clock.now += 400 * 86400
    run.manager.publish()
    head, bits = run.manager.latest()
    p = run.providers[0]
    assert p._allowed(range(len(p._load()["units"])), bits, "federated") == []
    assert run.coordinator.remediate()["erased"] == sum(len(q.artefacts()) for q in run.providers)


def test_shard_is_retired_when_the_budget_cannot_pay(make_run):
    run = make_run()
    co = run.coordinator
    cap = co.epsilon() + 1e-6
    co.contract["privacy"]["epsilonCap"] = cap  # changed in memory only
    _, _, consent_id = someone_trained(run)
    run.manager.revoke([consent_id])
    report = co.remediate()
    assert report["retired"] == [0] and report["synthetic"] == "withdrawn"
    assert list(co.model()) == ["1"]
    assert co.epsilon() <= cap


def test_provider_can_recompute_a_batch(make_run):
    run = make_run()
    entry = run.coordinator.lineage()[0][3]
    for receipt in entry["receipts"]:
        p = run.coordinator.providers[receipt["provider"]]
        assert p.recompute(receipt, run.coordinator.weights(0, 2)) is True
        assert p.recompute(receipt, run.coordinator.weights(0, 1)) is False


def test_state_survives_a_restart(make_run):
    from consenttrace.scenario import Run
    run = make_run()
    _, _, consent_id = someone_trained(run)
    run.manager.revoke([consent_id])
    again = Run(run.folder.parent, "health", run.test_clock)
    assert again.coordinator.blockers() == run.coordinator.blockers()
    again.coordinator.remediate()
    assert audit(again).ok
    again.close()
