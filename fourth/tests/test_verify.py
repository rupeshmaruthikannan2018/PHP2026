"""Each test plays someone cheating, including with the real signing keys."""

import copy
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import someone_trained
from consenttrace import bundle, verify
from consenttrace.crypto import Signer, b64, digest, leaf_hash, merkle_root, unb64

ROOT = Path(__file__).resolve().parents[1]


def problems(b, trust):
    return [c["check"] for c in verify.check(b, trust).checks if c["problems"]]


def resign_log(run, b, start):
    """A dishonest trainer re-signs its whole log after an edit."""
    for i in range(start, len(b["log"])):
        e = b["log"][i]
        e["prev"] = digest(b["log"][i - 1]) if i else None
        b["log"][i] = run.coordinator.signer.sign(e)


def first_batch(b):
    for i, e in enumerate(b["log"]):
        if e["type"] == "Round":
            for j, r in enumerate(e["receipts"]):
                key = f"{e['shard']}/{e['round']}/{e['gen']}"
                if b["batches"][r["provider"]][key]:
                    return i, j, r["provider"], key
    raise AssertionError


def test_untouched_passes(evidence):
    _, b, trust = evidence
    assert problems(b, trust) == []


def test_other_keys_are_noticed(evidence):
    _, b, trust = evidence
    assert problems(b, {**trust, "consentManager": Signer().public})


def test_hiding_a_person_from_a_batch(evidence):
    _, b, trust = evidence
    _, _, provider, key = first_batch(b)
    b["batches"][provider][key].pop()
    assert "Every person in every batch had a live, matching consent" in problems(b, trust)


def test_widening_a_consent(evidence):
    _, b, trust = evidence
    c = next(iter(b["consents"].values()))
    c["permission"]["expiresAt"] += 1
    assert "Every consent used is signed by the consent manager" in problems(b, trust)


def test_un_revoking(evidence):
    run, b, trust = evidence
    raw = bytes(len(unb64(b["lists"][b["heads"][-1]["listHash"]])))
    b["lists"][verify.sha(raw)] = b64(raw)
    b["heads"].append(run.manager.signer.sign({
        **b["heads"][-1], "seq": len(b["heads"]), "prev": digest(b["heads"][-1]),
        "listHash": verify.sha(raw)}))
    assert "Revocation lists are signed, in order, and never undone" in problems(b, trust)


def test_training_after_revocation_and_citing_the_old_list(make_run):
    """Trainer and provider collude: they ignore a revocation and backdate the batch."""
    run = make_run(train=False)
    victim = next(iter(run.providers[0]._artefacts.values()))
    old = run.manager.latest()
    stamp = old[0]["issuedAt"] + 0.001
    run.manager.revoke([victim["consentId"]])
    co, real = run.coordinator, (run.manager.latest, run.manager.record)
    run.manager.latest = lambda: old
    # The consent manager would refuse these entries. Suppose the trainer hides that.
    run.manager.record = lambda *args: True
    for p in run.providers:
        p.clock = lambda: stamp
    co.train()
    run.manager.latest, run.manager.record = real
    assert "Batches ran after the revocation list they cite, and before the next" in problems(
        bundle.audit_bundle(run), bundle.trust_file(run))


def test_rewriting_history_after_the_fact(evidence):
    run, b, trust = evidence
    run.manager.publish()
    b = copy.deepcopy(bundle.audit_bundle(run))
    b["log"][3]["at"] += 0.001
    resign_log(run, b, 3)
    assert problems(b, trust) == [
        "Batches ran after the revocation list they cite, and before the next"]


def test_dropping_the_end_of_the_log(evidence):
    run, _, trust = evidence
    run.manager.publish()
    b = copy.deepcopy(bundle.audit_bundle(run))
    del b["log"][-2:]
    assert problems(b, trust)


def test_changing_a_notice(evidence):
    _, b, trust = evidence
    next(iter(b["notices"].values()))["use"] = "Something else"
    assert problems(b, trust) == ["Every consent names the notice that was shown"]


def test_one_party_playing_two_roles(evidence):
    _, b, trust = evidence
    b["contract"]["auditor"]["key"] = b["contract"]["providers"][0]["key"]
    assert "Contract is signed by every party" in problems(b, trust)


def test_swapping_an_update(evidence):
    _, b, trust = evidence
    i, j, provider, _ = first_batch(b)
    raw = bytearray(unb64(b["payloads"][str(i)][provider]))
    raw[0] ^= 1
    b["payloads"][str(i)][provider] = b64(bytes(raw))
    assert problems(b, trust) == ["Model weights follow from the logged updates and nothing else"]


def test_serving_a_different_model(evidence):
    _, b, trust = evidence
    b["served"]["0"][0] += 1e-9
    assert problems(b, trust) == ["Model weights follow from the logged updates and nothing else"]


def test_unconsented_person_added_by_a_dishonest_provider(evidence):
    """The provider signs a receipt over a leaf that has no consent behind it."""
    run, b, trust = evidence
    i, j, provider, key = first_batch(b)
    leaf = {"unit": "f" * 32, "consentId": "e" * 32, "consentHash": "0" * 64, "record": "0" * 64}
    b["leaves"][provider]["new"] = leaf
    b["batches"][provider][key].append("new")
    leaves = [b["leaves"][provider][u] for u in b["batches"][provider][key]]
    receipt = b["log"][i]["receipts"][j]
    receipt["batchRoot"] = merkle_root([leaf_hash(v) for v in leaves]).hex()
    b["log"][i]["receipts"][j] = run.coordinator.providers[provider].signer.sign(receipt)
    resign_log(run, b, i)
    assert "Every person in every batch had a live, matching consent" in problems(b, trust)


def test_personal_receipt_with_someone_elses_batch(evidence):
    run, _, trust = evidence
    _, _, consent_id = someone_trained(run)
    mine = bundle.personal_receipt(run, consent_id)
    assert problems(mine, trust) == []
    mine["uses"][0]["leaf"] = {**mine["uses"][0]["leaf"], "record": "0" * 64}
    assert problems(mine, trust) == ["Each listed batch really contains this consent"]


def test_personal_receipt_names_nobody_else(evidence):
    run, _, _ = evidence
    provider, unit, consent_id = someone_trained(run)
    text = verify.canonical(bundle.personal_receipt(run, consent_id)).decode()
    others = [u for p in run.providers for u in p._artefacts if u != unit]
    assert not any(u in text for u in others)


@pytest.mark.parametrize("junk", [{}, {"format": "consenttrace-audit/2"},
                                  {"format": "consenttrace-audit/2", "contract": 5, "keys": {}}])
def test_junk_is_a_failure_not_a_crash(junk):
    assert not verify.check(junk).ok


def test_checker_runs_alone(evidence, tmp_path):
    _, b, trust = evidence
    bundle.write(tmp_path / "a.json.gz", b)
    bundle.write(tmp_path / "t.json", trust)
    script = tmp_path / "verify.py"
    script.write_bytes((ROOT / "consenttrace" / "verify.py").read_bytes())
    done = subprocess.run([sys.executable, "-I", str(script), str(tmp_path / "a.json.gz"),
                           "--trust", str(tmp_path / "t.json")], capture_output=True, text=True)
    assert done.returncode == 0 and "RESULT: PASS" in done.stdout, done.stdout + done.stderr


def test_ignoring_a_persons_use_limit(make_run):
    """A dishonest provider keeps using someone past the limit in their consent."""
    run = make_run(train=False, overrides={"privacy": {"epsilonCap": 400.0, "sampleRate": 0.9}})
    for p in run.providers:
        p._count = lambda *args: None  # it stops counting
    run.coordinator.train()
    assert problems(bundle.audit_bundle(run), bundle.trust_file(run))[0] == \
        "Each person's own use limit and latest choice were kept"


def test_training_under_a_replaced_consent(make_run):
    run = make_run(train=False)
    provider = run.providers[0]
    provider.replace_consent = lambda *args: None  # it keeps the old version
    for c in list(provider.consent_ids())[:40]:
        run.renew(c, "en", max_uses=2)
    run.test_clock.now += 10
    run.coordinator.train()
    assert "Each person's own use limit and latest choice were kept" in problems(
        bundle.audit_bundle(run), bundle.trust_file(run))
