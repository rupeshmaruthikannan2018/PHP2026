"""Reproduce the numbers in docs/RESULTS.md: python experiments/run.py health|finance|network|scale|notes"""

import json
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from consenttrace import bundle, verify  # noqa: E402
from consenttrace.consent import ConsentManager, is_revoked  # noqa: E402
from consenttrace.models import gradients, initial  # noqa: E402
from consenttrace.privacy import auditor_epsilon, model_epsilon  # noqa: E402
from consenttrace.provider import auc, featurise, score  # noqa: E402
from consenttrace.redact import redact, residue  # noqa: E402
from consenttrace.scenario import DAY, NETWORK, Run  # noqa: E402
from consenttrace.store import Store  # noqa: E402

LINEAR = {"kind": "logistic"}


def pooled(run, holdout):
    parts = [(d["x"][d["holdout"] == holdout], d["y"][d["holdout"] == holdout])
             for d in (p._load() for p in run.providers)]
    return np.vstack([x for x, _ in parts]), np.concatenate([y for _, y in parts])


def fit(x, y, l2=1e-3):
    """Plain logistic regression by Newton's method: no privacy, all data in one place."""
    w = np.zeros(x.shape[1])
    for _ in range(30):
        p = 1 / (1 + np.exp(-(x @ w)))
        hessian = (x * (p * (1 - p))[:, None]).T @ x / len(y) + l2 * np.eye(len(w))
        w -= np.linalg.solve(hessian, x.T @ (p - y) / len(y) + l2 * w)
    return w


def model_quality(name):
    out = {}
    with tempfile.TemporaryDirectory() as folder:
        run = Run(folder, "finance" if name == "network" else name)
        out["rows"] = run.set_up(overrides=NETWORK if name == "network" else None)
        co = run.coordinator
        out["intake"] = {p.name: p.intake() for p in run.providers}
        start = time.time()
        co.train()
        out["trainSeconds"] = round(time.time() - start, 1)
        rows = co.synthesise()
        start = time.time()
        release = co.release()
        out["releaseSeconds, with the auditor redoing everything"] = round(time.time() - start, 1)
        out["groups"] = release["groups"]
        x_test, y_test = pooled(run, True)
        x, y = pooled(run, False)
        c = co.contract
        synthetic = np.array([featurise(r, c) for r in rows])
        labels = np.array([r[c["label"]["name"]] for r in rows], dtype=float)
        out["people"] = {"train": len(y), "test": len(y_test)}
        out["auc"] = {
            "pooled, no privacy": auc(score(LINEAR, [fit(x, y)], x_test), y_test),
            "federated, private, 4 shards": auc(score(c["model"], list(co.model().values()), x_test), y_test),
            "trained on synthetic rows": auc(score(LINEAR, [fit(synthetic, labels)], x_test), y_test)}
        out["epsilon"] = {"model users": co.epsilon(), "receipt readers": auditor_epsilon(
            c, max(p.participations() for p in run.providers), 1)}

        start = time.time()
        evidence = bundle.audit_bundle(run)
        report = verify.check(evidence, bundle.trust_file(run))
        assert report.ok
        out["audit"] = {"seconds": round(time.time() - start, 1), "batches": report.batches,
                        "traced": report.traced}

        # One person leaves.
        entry = co.lineage()[0][5]
        provider = run.providers[0]
        victim = provider.leaves(f"0/5/{entry['gen']}")[0]
        run.manager.revoke([victim["consentId"]])
        start = time.time()
        done = co.remediate()
        out["one withdrawal"] = {
            "seconds": round(time.time() - start, 1), "rebuilt": done["rebuilt"],
            "share of training redone": sum(done["rebuilt"].values())
            / (c["training"]["rounds"] * c["training"]["shards"]),
            "auc after": auc(score(c["model"], list(co.model().values()), x_test), y_test),
            "epsilon after": co.epsilon()}
        # Then one percent of everyone, at once.
        everyone = [i for p in run.providers for i in p.consent_ids(held_only=True)]
        leaving = [str(v) for v in np.random.default_rng(3).choice(
            everyone, len(everyone) // 100, replace=False)]
        run.manager.revoke(leaving)
        start = time.time()
        done = co.remediate()
        out["one percent withdraw together"] = {
            "people": len(leaving), "seconds": round(time.time() - start, 1),
            "rebuilt": done["rebuilt"], "retired": done["retired"],
            "synthetic": done["synthetic"], "epsilon after": co.epsilon(),
            "auc after": auc(score(c["model"], list(co.model().values()), x_test), y_test)}
        assert verify.check(bundle.audit_bundle(run), bundle.trust_file(run)).ok
        out["epsilon by full rebuilds"] = {
            n: round(model_epsilon(c, c["training"]["rounds"] * (n + 1), n + 1), 2)
            for n in (0, 1, 2, 4, 8, 16)}
        out["noise reuse"] = noise_reuse(run)
        run.close()
    return out


def noise_reuse(run, trials=200):
    """Why a rebuild needs new noise: guess a person's gradient from old minus new update."""
    p, c = run.providers[0], run.coordinator.contract
    data = p._load()
    w = initial(c)
    members = np.flatnonzero((data["shard"] == 1) & ~data["holdout"])[:60].tolist()
    scale = c["training"]["fixedPoint"]

    def update(batch, gen):
        return p._update(batch, 1, 999, gen, w) / scale

    same, fresh = [], []
    for t in range(trials):
        i = members[t % len(members)]
        rest = [m for m in members if m != i]
        truth = gradients(c["model"], w, data["x"][[i]], data["y"][[i]])[0]
        for bucket, gen in ((same, 2 * t), (fresh, 2 * t + 1)):
            guess = update(members, 2 * t) - update(rest, gen)
            bucket.append(guess @ truth / (np.linalg.norm(guess) * np.linalg.norm(truth)))
    return {"mean cosine to the true gradient, same noise": float(np.mean(same)),
            "mean cosine to the true gradient, fresh noise": float(np.mean(fresh))}


def scale(count=100_000):
    now = time.time()
    manager = ConsentManager("cm", Store(":memory:"), lambda: now, capacity=2_000_000)
    notice = manager.add_notice({"id": "demo", "language": "en"})
    base = {"provider": "p", "consumer": "c", "purpose": "AITRAIN", "fields": ["a"],
            "created_at": now, "expires_at": now + DAY, "notice": notice}
    start = time.time()
    issued = manager.issue_many([{**base, "principal": f"{i:032x}"} for i in range(count)])
    issue = time.time() - start
    start = time.time()
    manager.revoke([a["consentId"] for a in issued[:count // 100]])
    publish = time.time() - start
    _, bits = manager.latest()
    start = time.time()
    hits = sum(is_revoked(bits, a["statusIndex"]) for a in issued)
    gate = time.time() - start
    assert hits == count // 100
    import zlib
    return {"consents signed per second": round(count / issue),
            "revocation checks per second": round(count / gate),
            "seconds to revoke 1,000 and publish": round(publish, 3),
            "list bytes for 2,000,000 consents": len(bits),
            "list bytes compressed, 1,000 revoked": len(zlib.compress(bits, 9))}


def notes():
    data = json.loads((Path(__file__).parent / "hard_notes.json").read_text(encoding="utf-8"))["notes"]
    found = held = total = kept = keepable = 0
    leaked = []
    for note in data:
        clean, _ = redact(note["text"])
        blocked = bool(residue(clean))
        for value in note["gone"]:
            total += 1
            if value not in clean:
                found += 1
            elif blocked:
                held += 1
            else:
                leaked.append([value, clean])
        for value in note["kept"]:
            keepable += 1
            kept += value in clean
    return {"identifiers": total, "masked": found, "held back with the record": held,
            "missed": len(leaked), "useful values kept": f"{kept} of {keepable}", "misses": leaked}


if __name__ == "__main__":
    name = sys.argv[1]
    result = {"scale": scale, "notes": notes}.get(name, lambda: model_quality(name))()
    path = Path(__file__).parent / "results" / f"{name}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(result, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, indent=1, ensure_ascii=False))
