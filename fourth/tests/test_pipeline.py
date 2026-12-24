import numpy as np
import pytest
from conftest import someone_trained
from consenttrace import bundle, standard, verify
from consenttrace.bundle import step_key
from consenttrace.consent import ConsentError, refusal
from consenttrace.coordinator import Offline, TrainingError, apply_update
from consenttrace.crypto import b64, discrete_gaussian, lot, prf
from consenttrace.models import gradients, initial, predict
from consenttrace.privacy import epsilon
from consenttrace.scenario import NETWORK, NotPossible


def audit(run):
    return verify.check(bundle.audit_bundle(run),
                        bundle.trust_file(run))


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
                   for a in p._artefacts.values())


def test_nothing_identifying_is_on_disk_or_in_evidence(make_run, monkeypatch):
    from consenttrace import scenario
    people = []
    real = scenario.make_identity
    monkeypatch.setattr(scenario, "make_identity", lambda rng: people.append(real(rng)) or people[-1])
    run = make_run()
    disk = b"".join(f.read_bytes() for f in run.folder.iterdir())
    evidence = verify.canonical(bundle.audit_bundle(run))
    assert len(people) == 500
    for person in people:
        for field in ("aadhaar", "phone", "email", "address"):
            assert person[field].encode() not in disk + evidence


def test_consent_rules(make_run):
    run = make_run(train=False)
    c = run.coordinator.contract
    provider = run.providers[0]
    good = next(iter(provider._artefacts.values()))
    now = run.clock()
    open_to_children = {**c, "children": {"allowed": True}}
    assert refusal(good, c, provider.name, now) is None
    child = {**good, "principal": {**good["principal"], "adult": False}}
    assert refusal(child, c, provider.name, now) == "child"
    assert refusal(child, open_to_children, provider.name, now) == "guardian"
    child["principal"]["guardian"] = {"ref": "g1", "adult": True, "verifiedBy": "they said so"}
    assert refusal(child, open_to_children, provider.name, now) == "guardian"
    child["principal"]["guardian"]["verifiedBy"] = "digital locker"
    assert refusal(child, open_to_children, provider.name, now) is None
    assert refusal(child, c, provider.name, now) == "child"
    assert refusal({**good, "purpose": "CAREMGT"}, c, provider.name, now) == "purpose"
    assert refusal(good, c, run.providers[1].name, now) == "parties"
    assert refusal(good, c, provider.name, good["permission"]["expiresAt"]) == "expired"
    assert refusal({**good, "permission": {**good["permission"], "uses": ["federated"]}},
                   c, provider.name, now, "synthetic") == "use"


def test_forged_consent_is_refused(make_run):
    run = make_run(train=False)
    provider = run.providers[0]
    real = next(iter(provider._artefacts.values()))
    _, bits = run.manager.latest()
    assert provider._consent_refusal({**real, "consentId": "x"}, bits, "federated") == "bad signature"


def test_masks_cancel_and_hide(make_run):
    run = make_run(train=False)
    names = sorted(p.name for p in run.providers)
    values = [np.array([1500, -2250, 3000]) * (i + 1) for i in range(3)]
    for present in (names, names[:2]):
        masked = [run.provider(n)._mask(v, ["test"], present) for n, v in zip(present, values)]
        total = sum(np.frombuffer(m, dtype="<u8") for m in masked).astype(np.int64)
        assert (total == sum(values[:len(present)])).all()
        assert np.abs(np.frombuffer(masked[0], dtype="<u8").astype(np.int64)).min() > 2**40


def test_revocation_blocks_then_remediation_clears(make_run):
    run = make_run()
    provider, unit, consent_id = someone_trained(run)
    run.manager.revoke([consent_id])
    assert failing(audit(run)) == ["Nothing in use today depends on a revoked consent"]
    assert list(run.coordinator.model()) == ["1"]  # even before anyone reacts
    with pytest.raises(TrainingError):
        run.coordinator.release()
    assert run.coordinator.react()[0] == 1 and provider.custody(unit)["state"] == "sealed"
    assert audit(run).ok, failing(audit(run))
    # About one invented person in ten never allowed synthetic data, so theirs stays in use.
    allowed = "synthetic" in run.manager.history(consent_id)[0]["permission"]["uses"]
    assert (run.coordinator.store.get("synthetic", "rows") is None) == allowed
    report = run.coordinator.remediate()
    assert list(report["rebuilt"]) == ["0"]
    result = audit(run)
    assert result.ok, failing(result)
    assert list(run.coordinator.model()) == ["0", "1"]
    assert run.coordinator.store.get("synthetic", "rows")
    mine = bundle.personal_receipt(run, consent_id)
    assert mine["uses"] and not any(u["inCurrentModel"] for u in mine["uses"])
    checked = verify.check(mine, bundle.trust_file(run))
    assert checked.ok, failing(checked)


def test_rebuilt_model_equals_one_that_never_saw_the_person(make_run):
    """Train from the start without the person, on the same random numbers."""
    run = make_run()
    co, c = run.coordinator, run.coordinator.contract
    provider, unit, consent_id = someone_trained(run)
    run.withdraw([consent_id])
    co.remediate()
    weights = co.weights(0, 0)
    _, bits = run.manager.latest()
    names = sorted(p.name for p in run.providers)
    limit = int(c["privacy"]["sampleRate"] * 2.0**64)
    for round_no, entry in sorted(co.lineage()[0].items()):
        gen, payloads = entry["gen"], {}
        for p in run.providers:
            data = p._load()
            assert unit not in data["index"]
            p._uses = {}  # count each person's use limit as it stood at this step
            for e in co.log[:entry["index"]]:
                if e["type"] == "Round":
                    p._count(step_key(e), p.leaves(step_key(e)))
            seed = prf(p._noise, "sample", c["id"], 0, round_no, gen)
            batch = p._allowed([i for i, u in enumerate(data["units"]) if data["shard"][i] == 0
                                and not data["holdout"][i] and lot(seed, u) < limit],
                               bits, "federated")
            payloads[p.name] = b64(p._mask(p._update(batch, 0, round_no, gen, weights),
                                           ["round", 0, round_no, gen], names))
        weights = apply_update(weights, co._sum(payloads).tolist(), c["training"])
    assert weights == co.weights(0, 6)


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
        run.providers[0].contribute(0, 1, 0, run.coordinator.weights(0, 0), head, bits,
                                    sorted(p.name for p in run.providers))


def test_revocation_during_a_batch_discards_it(make_run):
    run = make_run(train=False)
    co, last = run.coordinator, run.providers[-1]
    real, state = last.contribute, {}

    def slow(*args):
        out = real(*args)
        if not state:
            state["done"] = True
            run.manager.revoke([next(iter(run.providers[0]._artefacts.values()))["consentId"]])
        return out

    last.contribute = slow
    co.train()
    assert [e["type"] for e in co.log].count("Discard") == 1
    co.release() if not co.blockers() else co.remediate()
    assert audit(run).ok


def test_auditor_accepts_that_people_who_left_midway_were_skipped(make_run):
    run = make_run(train=False)
    co, first = run.coordinator, run.providers[0]
    co._round(0, 1)
    data = first._load()
    unused = [u for i, u in enumerate(data["units"])
              if data["shard"][i] == 0 and not data["holdout"][i] and not first.batches_of(u)]
    run.manager.revoke([first._artefacts[u]["consentId"] for u in unused])
    co.train()
    assert co._inspect([e for e in co.log if e["type"] == "Round"]) == []


def test_stale_and_rolled_back_lists_are_refused(make_run):
    run = make_run(train=False)
    old = run.manager.latest()
    run.manager.revoke([next(iter(run.providers[0]._artefacts.values()))["consentId"]])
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
    assert run.coordinator.remediate()["erased"] == sum(len(q._artefacts) for q in run.providers)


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


# --- The independent auditor


def test_auditor_catches_a_provider_that_makes_up_updates(make_run):
    run = make_run(train=False)
    cheat = run.providers[0]
    honest = cheat._update
    cheat._update = lambda batch, *rest: honest(batch[1:], *rest)  # quietly skips one person
    run.coordinator.train()
    with pytest.raises(TrainingError, match="hospital-a.*not computed from the listed records"):
        run.coordinator.release()
    assert run.coordinator.last_release() is None


def test_auditor_catches_poisoned_data_and_swapped_keys(make_run):
    run = make_run(train=False)
    provider = run.providers[0]
    provider._load()["y"] = 1 - provider._load()["y"]  # trains on flipped outcomes
    run.coordinator.train()
    with pytest.raises(TrainingError, match="not computed from the listed records"):
        run.coordinator.release()
    provider._noise = b"x" * 32
    with pytest.raises(TrainingError, match="noise key"):
        run.coordinator.release()


def test_auditor_catches_choosing_who_is_sampled(make_run):
    run = make_run(train=False)
    provider = run.providers[0]
    real = provider._allowed
    provider._allowed = lambda drawn, *rest: real(drawn, *rest)[1:]
    run.coordinator.train()
    with pytest.raises(TrainingError, match="left out"):
        run.coordinator.release()


def test_release_without_the_auditor_fails_the_check(make_run):
    run = make_run(train=False)
    run.coordinator.train()
    run.auditor.inspect, real = lambda *a: [], run.auditor.inspect
    run.coordinator.release()
    assert failing(audit(run)) == ["An independent auditor redid every step in use"]
    run.auditor.inspect = real


# --- A neural network


def test_network_gradients_match_finite_differences():
    rng = np.random.default_rng(0)
    model = {"kind": "network", "hidden": 3, "seed": "s"}
    x, y = rng.normal(size=(4, 5)), np.array([0.0, 1, 1, 0])
    w = rng.normal(size=(5 + 1) * 3 + 1)

    def loss(v):
        p = predict(model, v, x)
        return -(y * np.log(p) + (1 - y) * np.log(1 - p))

    slow = np.array([(loss(w + d) - loss(w - d)) / 2e-6 for d in np.eye(len(w)) * 1e-6]).T
    assert np.allclose(gradients(model, w, x, y), slow, atol=1e-6)


def test_network_runs_end_to_end(make_run):
    run = make_run(overrides=NETWORK)
    c = run.coordinator.contract
    assert c["model"]["hidden"] and initial(c) == verify.starting_weights(c)
    _, _, consent_id = someone_trained(run)
    run.withdraw([consent_id])
    run.coordinator.remediate()
    assert audit(run).ok, failing(audit(run))


# --- Noise


def test_discrete_noise_has_the_right_shape():
    for sigma in (3.0, 4096.0):
        v = discrete_gaussian(b"k" * 32, 200_000, sigma)
        assert v.dtype == np.int64
        assert abs(v.mean()) < 4 * sigma / 200_000**0.5
        assert v.std() == pytest.approx(sigma, rel=0.01)
    assert np.mean(np.abs(v) <= sigma) == pytest.approx(0.6827, abs=0.005)


# --- Someone goes offline


def go_offline(provider, *methods):
    def gone(*args):
        raise Offline(provider.name)
    for m in methods or ("ping", "contribute", "synthesise", "evaluate", "erase_ended", "tainted"):
        setattr(provider, m, gone)


def test_training_goes_on_without_one_provider(make_run):
    run = make_run(train=False)
    real, calls = run.providers[2].contribute, []

    def flaky(*args):
        calls.append(1)
        if len(calls) > 3:
            go_offline(run.providers[2], "ping", "contribute", "evaluate")
            raise Offline("hospital-c")
        return real(*args)

    run.providers[2].contribute = flaky
    run.coordinator.train()
    run.coordinator.release()
    sizes = [len(e["receipts"]) for e in run.coordinator.log if e["type"] == "Round"]
    assert sizes[:3] == [3, 3, 3] and set(sizes[3:]) == {2}
    assert audit(run).ok, failing(audit(run))


def test_two_providers_down_stops_training(make_run):
    run = make_run(train=False)
    for p in run.providers[1:]:
        go_offline(p)
    with pytest.raises(TrainingError, match="too few providers"):
        run.coordinator.train()


def test_withdrawal_while_a_provider_is_offline_pauses_everything(make_run):
    run = make_run()
    _, _, consent_id = someone_trained(run)
    gone = run.providers[2]
    go_offline(gone)
    assert run.coordinator.model()  # nothing changed, so the last answer still holds
    with pytest.raises(TrainingError, match="offline"):
        run.withdraw([consent_id])
    with pytest.raises(TrainingError):
        run.coordinator.model()
    for m in ("ping", "contribute", "synthesise", "evaluate", "erase_ended", "tainted"):
        delattr(gone, m)
    run.coordinator.remediate()
    assert len(run.coordinator.model()) == 2 and audit(run).ok


def test_consent_manager_refuses_a_forked_or_late_log(make_run):
    run = make_run(train=False)
    with pytest.raises(ConsentError, match="does not continue"):
        run.manager.record(1, "0" * 64)
    seq = run.manager.latest()[0]["seq"]
    run.manager.publish()
    assert run.manager.record(2, "0" * 64, seq) is False


def test_a_stop_between_registering_and_saving_is_repaired(make_run):
    from consenttrace.scenario import Run
    run = make_run(train=False)
    co = run.coordinator
    real = co.store.put
    co.store.put = lambda kind, *a: (_ for _ in ()).throw(KeyboardInterrupt()) if kind == "log" else real(kind, *a)
    with pytest.raises(KeyboardInterrupt):
        co._append({"type": "Start", "contract": "again"})
    co.store.put = real
    again = Run(run.folder.parent, "health", run.test_clock)
    assert again.coordinator.log[-1]["contract"] == "again" and len(again.coordinator.log) == 2
    again.close()


# --- What a person can choose, and prove


def steps_of(run, unit):
    return [e for e in run.coordinator.log if e["type"] == "Round" for p in run.providers
            if any(v["unit"] == unit for v in p.leaves(bundle.step_key(e)))]


def test_a_persons_own_use_limit_is_never_passed(make_run):
    often = {"privacy": {"epsilonCap": 400.0, "sampleRate": 0.9}}
    run = make_run(overrides=often)
    limited = [(p, c) for p in run.providers for c in p._artefacts.values()
               if c["permission"]["maxUses"]]
    counts = [(len(steps_of(run, c["principal"]["ref"])), c["permission"]["maxUses"])
              for _, c in limited]
    assert {k for _, k in counts} == {2, 5} and all(n <= k for n, k in counts)
    assert sum(n == k for n, k in counts) > len(counts) / 2  # the limit was really reached
    # A rebuild counts the old steps too.
    _, victim = next((p, c) for p, c in limited if steps_of(run, c["principal"]["ref"]))
    run.withdraw([victim["consentId"]])
    run.coordinator.remediate()
    assert all(len(steps_of(run, c["principal"]["ref"])) <= c["permission"]["maxUses"] for _, c in limited)
    assert verify.check(bundle.audit_bundle(run), bundle.trust_file(run)).ok


def test_the_auditor_notices_a_person_left_out_without_a_reason(make_run):
    run = make_run(train=False, overrides={"privacy": {"epsilonCap": 400.0, "sampleRate": 0.9}})
    provider = run.providers[0]
    unit = next(u for u, c in provider._artefacts.items() if c["permission"]["maxUses"] is None
                and not provider._load()["holdout"][provider._load()["index"][u]])
    allowed = provider._allowed
    provider._allowed = lambda *a: [i for i in allowed(*a) if provider._load()["units"][i] != unit]
    run.coordinator.train()
    with pytest.raises(TrainingError, match="left out"):
        run.coordinator.release()


def test_renewing_and_changing_a_consent(make_run):
    run = make_run()
    _, unit, first = someone_trained(run)
    used = len(steps_of(run, unit))
    second = run.renew(first, "hi", max_uses=2, synthetic=False)
    assert run.coordinator.live_synthetic() is None  # that use was ended, the model was not
    assert run.coordinator.model()
    run.coordinator.remediate()
    assert run.coordinator.live_synthetic()
    receipt = bundle.personal_receipt(run, first)  # the old ID still leads to the person
    assert receipt["consent"]["consentId"] == second and len(receipt["versions"]) == 2
    assert len([u for u in receipt["uses"] if u["receipt"]["type"] == "BatchReceipt"]) == used
    trust = bundle.trust_file(run)
    assert verify.check(receipt, trust).ok and verify.check(bundle.audit_bundle(run), trust).ok
    with pytest.raises(ConsentError):  # an old version cannot be replaced twice
        run.manager.issue_many([{**request_like(run, first), "replaces": first}])
    # Withdrawing the new version reaches training done under the old one.
    run.withdraw([second])
    assert run.manager.revoked_at(first) and run.coordinator.blockers()
    with pytest.raises(NotPossible):
        run.renew(second, "en")
    run.coordinator.remediate()
    assert verify.check(bundle.audit_bundle(run), trust).ok


def request_like(run, consent_id):
    c = run.manager.artefact(consent_id)
    return {"provider": c["dataProvider"], "consumer": c["dataConsumer"], "purpose": c["purpose"],
            "principal": c["principal"]["ref"], "fields": c["fields"], "created_at": 0,
            "expires_at": 1, "notice": c["notice"]}


def test_proof_of_removal(make_run):
    run = make_run()
    provider, unit, consent_id = someone_trained(run)
    with pytest.raises(NotPossible, match="not been withdrawn"):
        run.prove_removal(consent_id)
    run.withdraw([consent_id])
    with pytest.raises(NotPossible, match="rebuilt first"):
        run.prove_removal(consent_id)
    co, consent = run.coordinator, run.manager.artefact(consent_id)
    old = co.last_release()
    chain = [e for e in co.log if e["type"] == "Round"]
    with pytest.raises(ValueError, match="still in the model"):
        run.auditor.certify_removal(co.contract, consent, old, chain, *run.fresh_list())
    hidden = [e for e in chain if not any(v["unit"] == unit for v in provider.leaves(bundle.step_key(e)))]
    with pytest.raises(ValueError, match="missing|do not lead"):
        run.auditor.certify_removal(co.contract, consent, old, hidden, *run.fresh_list())
    co.remediate()
    proof = run.prove_removal(consent_id)
    assert proof["release"] == co.last_release()["index"] > old["index"]
    receipt, trust = bundle.personal_receipt(run, consent_id), bundle.trust_file(run)
    assert receipt["removal"] == proof and verify.check(receipt, trust).ok
    receipt["removal"] = {**proof, "person": "someone else"}
    assert not verify.check(receipt, trust).ok


def test_rebuild_plan_matches_what_happens(make_run):
    run = make_run()
    _, _, consent_id = someone_trained(run)
    run.withdraw([consent_id])
    plan = run.coordinator.plan()
    report = run.coordinator.remediate()
    assert plan["steps"] == sum(report["rebuilt"].values()) and plan["drops"] == report["retired"]
    assert plan["epsilonAfter"] == pytest.approx(run.coordinator.epsilon())


def test_consents_ending_soon_and_escalation(make_run):
    run = make_run()
    ending = run.ending()
    ends = [run.manager.artefact(c)["permission"]["expiresAt"] for c in ending]
    assert ends and ends == sorted(ends) and ends[-1] < run.clock() + 30 * 86400
    renewed = run.renew(ending[0], "en")
    assert ending[0] not in run.ending() and renewed not in run.ending()
    run.request("grievance", renewed, "Too slow")
    assert not run.desk.requests()[0]["escalated"]
    run.test_clock.now += 61 * 86400
    assert run.desk.requests()[0]["escalated"] and not run.desk.requests()[0]["late"]


def test_standard_consent_record(make_run):
    run = make_run()
    _, _, consent_id = someone_trained(run)
    run.renew(consent_id, "ta", max_uses=5)
    run.withdraw([consent_id])
    record = standard.consent_record(bundle.personal_receipt(run, consent_id), run.clock())
    assert [e["@type"] for e in record["dpv:hasConsentStatus"]] == [
        "dpv:ConsentGiven", "dpv:ConsentGiven", "dpv:ConsentWithdrawn"]
    assert record["dpv:hasProcess"]["ct:maxTrainingSteps"] == 5
    assert verify.signed_by(run.manager.public, record["ct:signedConsent"])


def offline(*args):
    raise Offline("hospital did not answer")


def test_a_renewal_that_breaks_halfway_is_finished_later(make_run, monkeypatch):
    run = make_run()
    provider, unit, first = someone_trained(run)
    with monkeypatch.context() as broken:
        broken.setattr(provider, "replace_consent", offline)
        with pytest.raises(NotPossible, match="saved"):
            run.renew(first, "en", max_uses=2)
        with pytest.raises(Offline):
            run.housekeep()
    assert provider.current_consent(unit) == first
    assert run.housekeep() == ["renewals"] and run.housekeep() == []
    assert provider.current_consent(unit) == run.manager.history(first)[-1]["consentId"] != first
    assert audit(run).ok


def test_joining_while_the_provider_is_offline_leaves_nothing_behind(make_run, monkeypatch):
    run = make_run(train=False)
    monkeypatch.setattr(run.providers[0], "ingest", offline)
    given = run.manager.counts()["withdrawn"]
    values = {"age": 61, "sex": "F", "kappa": 1.2, "lambda": 1.4, "mgus": 0, "death": 0}
    with pytest.raises(NotPossible, match="nothing was saved"):
        run.enrol(run.providers[0].name, "en", True, values, "Meena", "", True)
    assert run.manager.counts()["withdrawn"] == given + 1
