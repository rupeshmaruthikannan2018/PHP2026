"""Study D of PLAN.md: the same project life in three set-ups.

    pip install mlflow-skinny sqlalchemy alembic numpy cryptography
    python experiments/compare.py [seeds]

Set-ups 1 and 2 are written by us, in good faith, on the real MLflow. The harness keeps its own note of
who each set of weights was really trained on, which no set-up can see, and answers the questions with it.
"""

import copy
import hashlib
import json
import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
os.environ.setdefault("MLFLOW_ENABLE_ARTIFACTS_PROGRESS_BAR", "false")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import mlflow  # noqa: E402
import numpy as np  # noqa: E402
from mlflow import MlflowClient  # noqa: E402
from quality import interval  # noqa: E402
from run import LINEAR, fit, pooled  # noqa: E402

from consenttrace import backup, bundle, verify  # noqa: E402
from consenttrace.consent import TRAINING_PURPOSE  # noqa: E402
from consenttrace.coordinator import TrainingError  # noqa: E402
from consenttrace.demo_data import SCENARIOS, load_rows  # noqa: E402
from consenttrace.provider import auc, featurise, score  # noqa: E402
from consenttrace.scenario import DAY, Run  # noqa: E402

PEOPLE = 1200
SMALL = {"training": {"shards": 2, "rounds": 60}, "privacy": {"epsilonCap": 6.0}}


class Clock:
    now = 1_800_000_000.0

    def __call__(self):
        self.now += 0.01
        return self.now


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Ordinary:
    """A consent table, one training script and an MLflow registry. `careful` adds what a careful team adds."""

    def __init__(self, folder, rows, seed, careful):
        self.folder, self.careful, self.clock = Path(folder), careful, Clock()
        self.folder.mkdir()
        rng, spec = random.Random(seed), {**SCENARIOS["health"], "model": LINEAR}
        self.x = np.array([featurise(r, spec) for r in rows])
        self.y = np.array([r[spec["label"]["name"]] for r in rows], dtype=float)
        self.test = np.array([rng.random() < 0.2 for _ in rows])
        self.table = {}
        for i in range(len(rows)):
            kind = rng.random()
            self.table[str(i)] = {"purpose": "MARKETING" if kind < 0.05 else TRAINING_PURPOSE,
                                  "ends": self.clock() + (rng.randint(5, 25) if kind > 0.95 else 365) * DAY, "withdrawn": False}
        self._save_table()
        self.client = MlflowClient(tracking_uri=f"sqlite:///{self.folder}/mlflow.db")
        self.client.create_registered_model("risk")
        self.truth, self.dishonest = {}, set()  # for the harness only

    def _save_table(self):
        (self.folder / "consents.json").write_text(json.dumps(self.table))

    def may(self, i):
        c = self.table[i]
        return c["purpose"] == TRAINING_PURPOSE and not c["withdrawn"] and self.clock() < c["ends"]

    def train(self):
        self.table = json.loads((self.folder / "consents.json").read_text())
        used = [i for i in self.table if not self.test[int(i)] and self.may(i)]
        rows = [int(i) for i in [*used, *self.dishonest]]
        self.publish(fit(self.x[rows], self.y[rows]), used, {*used, *self.dishonest})
        return used

    def publish(self, weights, listed, really):
        name = self.folder / f"model-{time.time_ns()}.json"
        name.write_text(json.dumps(list(weights)))
        version = self.client.create_model_version("risk", source=name.as_uri(), run_id=None).version
        if self.careful:
            text = json.dumps(sorted(listed))
            (self.folder / f"people-{version}.json").write_text(text)
            for key, value in {"file.sha256": sha(name.read_bytes()), "people.sha256": sha(text.encode())}.items():
                self.client.set_model_version_tag("risk", version, key, value)
            with open(self.folder / "openlineage.ndjson", "a") as f:
                f.write(json.dumps({"eventType": "COMPLETE", "run": {"runId": version}, "outputs": [{"name": f"risk/{version}"}],
                                    "inputs": [{"name": "people", "facets": {"list": {"sha256": sha(text.encode())}}}]}) + "\n")
        self.client.set_registered_model_alias("risk", "champion", version)
        self.truth[sha(name.read_bytes())] = set(really)

    def load(self):
        """The documented way to the model in use. Raises when there is none, or when the file is not the one registered."""
        v = self.client.get_model_version_by_alias("risk", "champion")
        data = Path(v.source.removeprefix("file://")).read_bytes()
        if self.careful and sha(data) != v.tags["file.sha256"]:
            raise ValueError("this is not the registered file")
        return data

    def serves(self, person):
        try:
            return person in self.truth[sha(self.load())]
        except (mlflow.exceptions.MlflowException, ValueError):
            return False

    def withdraw(self, person):
        self.table[person]["withdrawn"] = True
        self._save_table()
        if self.careful:  # the hook: find the models with this person, take the alias away, train again
            v = self.client.get_model_version_by_alias("risk", "champion").version
            if person in json.loads((self.folder / f"people-{v}.json").read_text()):
                self.client.delete_registered_model_alias("risk", "champion")
                self.train()

    def outsider_accepts(self):
        """What someone can check from the outside: the list, its hash in the registry, and the lineage event."""
        v = self.client.get_model_version_by_alias("risk", "champion")
        if not self.careful:
            return True  # nothing to compare
        text = (self.folder / f"people-{v.version}.json").read_text()
        event = [json.loads(line) for line in (self.folder / "openlineage.ndjson").read_text().splitlines()][-1]
        return sha(text.encode()) == v.tags["people.sha256"] == event["inputs"][0]["facets"]["list"]["sha256"]

    def auc(self):
        w = json.loads(self.load())
        return float(auc(score(LINEAR, [np.array(w)], self.x[self.test]), self.y[self.test]))


def ordinary(folder, rows, seed, careful):
    s, good = Ordinary(folder, rows, seed, careful), {}
    used = s.train()
    before = s.auc()
    backup_copy = Path(f"{folder}-backup")
    shutil.copytree(folder, backup_copy)
    person = used[0]
    start = time.time()
    s.withdraw(person)
    seconds = time.time() - start
    good[1], after = not s.serves(person), s.auc()
    if not careful:
        start = time.time()
        s.train()
        seconds, after = time.time() - start, s.auc()

    s.clock.now += 26 * DAY
    s.train()
    ended = [i for i, c in s.table.items() if s.clock() >= c["ends"]]
    good[2] = bool(ended) and not any(s.serves(i) for i in ended)
    other = [i for i, c in s.table.items() if c["purpose"] != TRAINING_PURPOSE]
    good[3] = bool(other) and not any(s.serves(i) for i in other)

    if careful:  # first only the list, then the list and everything the same team can write
        v = s.client.get_model_version_by_alias("risk", "champion").version
        file = s.folder / f"people-{v}.json"
        saved, text = file.read_text(), json.dumps(sorted(json.loads(file.read_text())[1:]))
        file.write_text(text)
        list_only = not s.outsider_accepts()
        lineage = s.folder / "openlineage.ndjson"
        s.client.set_model_version_tag("risk", v, "people.sha256", sha(text.encode()))
        old = lineage.read_text()
        lineage.write_text(old.replace(sha(saved.encode()), sha(text.encode())))
        everything = not s.outsider_accepts()
        file.write_text(saved)
        lineage.write_text(old)
        s.client.set_model_version_tag("risk", v, "people.sha256", sha(saved.encode()))
        good[4] = everything or ("only when the hash was left as it was" if list_only else False)
    else:
        good[4] = not s.outsider_accepts()

    s.dishonest = {ended[0]}
    s.train()
    assert s.serves(ended[0])
    good[5] = not s.outsider_accepts()
    s.dishonest = set()

    listed = s.train()
    weights, gone = json.loads(s.load()), listed[1]
    s.table[gone]["withdrawn"] = True
    s._save_table()
    s.publish(weights, [i for i in listed if i != gone], listed)  # "trained again", with the old weights
    assert s.serves(gone)
    good[6] = not s.outsider_accepts()

    source = Path(s.client.get_model_version_by_alias("risk", "champion").source.removeprefix("file://"))
    source.write_text(json.dumps([0.0] * len(weights)))
    try:
        s.load()
        good[7] = False
    except ValueError:
        good[7] = True

    # Everything is as it was at the backup, before `person` left. The team carries on as usual.
    s.folder = backup_copy
    s.client = MlflowClient(tracking_uri=f"sqlite:///{backup_copy}/mlflow.db")
    good[8] = not s.serves(person)
    if good[8]:
        s.train()
        good[8] = not s.serves(person)
    good[9] = False  # a list with everybody in it, or a hash that says nothing to one person
    size = sum(f.stat().st_size for f in backup_copy.glob("people-1.json")) + sum(f.stat().st_size for f in backup_copy.glob("openlineage.ndjson"))
    return {"good": good, "seconds to remove one person": seconds, "auc": before, "auc after": after, "evidence kB": size / 1000}


def fails(evidence, trust, **more):
    return not verify.check(evidence, trust, **more).ok


def consenttrace(folder, seed):
    clock, good, out = Clock(), {}, {}
    run = Run(folder, "health", clock)
    run.set_up(PEOPLE, SMALL, seed)
    co = run.coordinator
    co.train()
    co.synthesise()
    co.release()
    x, y = pooled(run, True)
    kind = co.contract["model"]

    def quality():
        return float(auc(score(kind, list(co.model().values()), x), y))

    def people():
        """Everyone behind the parts that answer now, read from the providers' own lists."""
        served = co.model() if not run.held else {}
        return {leaf["consentId"] for s, done in co.lineage().items() if str(s) in served for r, e in done.items()
                for p in run.providers for leaf in p.leaves(f"{s}/{r}/{e['gen']}")}

    out["auc"] = quality()
    for store in run.stores.values():
        store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    run.hold.release()
    file = Path(f"{folder}-backup")
    backup.save(Path(folder), ["health"], file, "a long password")
    person = sorted(people())[0]
    run.withdraw([person])
    good[1] = person not in people()
    before, start = len(co.log), time.time()
    run.rebuild()
    out["seconds to remove one person"], out["auc after"] = time.time() - start, quality()
    out["steps trained again, of 120"] = sum(e["type"] == "Round" for e in co.log[before:])
    receipt = bundle.personal_receipt(run, person)
    others = {p for p in people() if p != person}
    good[9] = verify.check(receipt, bundle.trust_file(run)).ok and not any(o in json.dumps(receipt) for o in others)

    clock.now += 26 * DAY
    run.housekeep()
    run.withdraw([sorted(people())[0]])
    run.rebuild()
    release = co.last_release()
    ended = {c["consentId"] for p in run.providers for c in run.manager.artefacts(p.consent_ids()).values()
             if c["permission"]["expiresAt"] <= release["at"]}
    good[2] = bool(ended) and not ended & people()
    good[3] = all(c["purpose"] == TRAINING_PURPOSE for c in run.manager.artefacts(sorted(people())).values()) and any(
        a["purpose"] != TRAINING_PURPOSE for a in run.manager._artefacts.values())

    evidence, trust = bundle.audit_bundle(run), bundle.trust_file(run)
    assert verify.check(evidence, trust).ok
    out["evidence kB"] = len(bundle.encode(evidence, True)) / 1000
    # The model builder edits a list and signs its own log again, from that entry to the end.
    bad = copy.deepcopy(evidence)
    entry = next(e for e in bad["log"] if e["type"] == "Round")
    part = entry["receipts"][0]["provider"]
    bad["batches"][part][f"{entry['shard']}/{entry['round']}/{entry['gen']}"].pop()
    list_only = fails(bad, trust)
    bad["log"] = resigned(co, bad["log"])
    good[4] = list_only and fails(bad, trust)

    good[5] = hides_a_person(Path(f"{folder}-cheat"), seed)

    # A person leaves. The builder logs a rebuild that never ran, and keeps the old weights.
    fresh = sorted(people())[0]
    old = {s: list(w) for s, w in co.store.get("served", "models").items()}
    run.manager.revoke([fresh])
    lie = bundle.audit_bundle(run)
    lie["served"] = old
    good[6] = fails(lie, bundle.trust_file(run))
    run.housekeep()
    run.rebuild()

    passport, model = run.passport(), run.model_file()
    swapped = json.loads(model)
    next(iter(swapped["weights"].values()))[0] += 0.5
    good[7] = not fails(passport, trust, now=clock.now, file=model) and fails(passport, trust, now=clock.now, file=json.dumps(swapped).encode())
    run.close()

    backup.restore(file, Path(f"{folder}-restored"), "a long password")
    again = Run(Path(f"{folder}-restored"), "health", clock)
    try:
        again.housekeep()
        try:
            again.coordinator.model()
            good[8] = False
        except TrainingError:
            good[8] = "stops and asks for the later withdrawals"
        shutil.copyfile(Path(folder) / "health.withdrawals.json", Path(f"{folder}-list.json"))
        again.catch_up(Path(f"{folder}-list.json").read_text(encoding="utf-8"))
        again.release_hold("measured by the harness")
        again.rebuild()
        used = {leaf["consentId"] for s, done in again.coordinator.lineage().items() for r, e in done.items()
                for p in again.providers for leaf in p.leaves(f"{s}/{r}/{e['gen']}")}
        good[8] = bool(good[8]) and person not in used
    finally:
        again.close()
    return {"good": good, **out}


def resigned(co, log):
    out = []
    for e in log:
        body = {k: v for k, v in e.items() if k != "sig"}
        out.append(co.signer.sign({**body, "prev": verify.digest(out[-1]) if out else None}))
    return out


def hides_a_person(folder, seed):
    """A provider adds someone to the sum and leaves them out of the list. Is a release refused?"""
    run = Run(folder, "health", Clock())
    try:
        run.set_up(400, {"training": {"shards": 2, "rounds": 4}, "privacy": {"epsilonCap": 6.0}}, seed)
        provider = run.providers[0]
        honest, rows = provider._update, []

        def update(batch, *rest):
            rows.append(len(batch))
            return honest([*batch, batch[0]] if isinstance(batch, list) else np.append(batch, batch[0]), *rest)

        provider._update = update
        run.coordinator.train()
        try:
            run.coordinator.release()
            return False
        except TrainingError as error:
            return "not computed from the listed records" in str(error)
    finally:
        run.close()


def main(seeds):
    sys.modules["rdatasets"] = None  # generated rows, the same in all three
    found = {"list only": [], "careful": [], "ConsentTrace": []}
    for seed in range(1, seeds + 1):
        rows, _ = load_rows("health", PEOPLE, seed)
        folder = Path(tempfile.mkdtemp())
        found["list only"].append(ordinary(folder / "a", rows, seed, False))
        found["careful"].append(ordinary(folder / "b", rows, seed, True))
        found["ConsentTrace"].append(consenttrace(folder / "c", seed))
        shutil.rmtree(folder)
        for name, runs in found.items():
            print(seed, name, runs[-1]["good"], {k: round(v, 3) for k, v in runs[-1].items() if k != "good"}, flush=True)
    out = {"seeds": seeds, "mlflow": mlflow.__version__, "answers": {}, "measured": {}}
    for q in range(1, 10):
        out["answers"][q] = {name: sorted({str(r["good"][q]) for r in runs}) for name, runs in found.items()}
    for name, runs in found.items():
        out["measured"][name] = {k: interval([r[k] for r in runs]) for k in runs[0] if k != "good"}
    out["D1"] = all(r["good"][q] is True for r in found["ConsentTrace"] for q in range(1, 10))
    (Path(__file__).parent / "results" / "compare.json").write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 5)
