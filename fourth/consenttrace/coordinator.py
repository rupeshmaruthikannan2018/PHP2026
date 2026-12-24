"""The training data consumer's side: runs rounds, keeps the log, gates every release.

It only ever sees masked, noisy updates and signed receipts, never a record.
"""

import numpy as np

from .consent import check_head
from .contract import check_contract, contract_hash, dimension
from .crypto import Signer, b64, digest, sha, unb64, verify, weights_hash
from .privacy import auditor_epsilon, model_epsilon


class TrainingError(Exception):
    pass


class BudgetExhausted(TrainingError):
    pass


class Coordinator:
    def __init__(self, name, store, clock):
        self.name = name
        self.store = store
        self.clock = clock
        key = store.get("meta", "key")
        if key is None:
            key = Signer().private_bytes.hex()
            store.put("meta", "key", key)
        self.signer = Signer(bytes.fromhex(key))
        self.contract = store.get("meta", "contract")
        self.log = sorted(store.all("log").values(), key=lambda e: e["index"])
        self.manager = None
        self.providers = {}

    def connect(self, manager, providers):
        self.manager = manager
        self.providers = {p.name: p for p in providers}
        manager.anchor_to(self.log_head)

    def start(self, contract):
        check_contract(contract)
        if self.log:
            raise TrainingError("this coordinator already has a contract")
        self.contract = contract
        self.store.put("meta", "contract", contract)
        self._append({"type": "Start", "contract": contract_hash(contract)})

    # --- The log

    def log_head(self):
        if not self.log:
            return None
        return {"length": len(self.log), "hash": digest(self.log[-1])}

    def _append(self, body):
        entry = self.signer.sign({
            "index": len(self.log), "prev": digest(self.log[-1]) if self.log else None,
            "at": self.clock(), **body})
        self.store.put("log", entry["index"], entry)
        self.log.append(entry)
        return entry

    # --- State derived from the log

    def lineage(self):
        """For each live shard, the log entry behind each round of its current model."""
        shards = {s: {} for s in range(self.contract["training"]["shards"])}
        for e in self.log:
            if e["type"] == "Round":
                shards[e["shard"]][e["round"]] = e
            elif e["type"] == "Rollback":
                shards[e["shard"]] = {
                    r: v for r, v in shards[e["shard"]].items() if r <= e["toRound"]}
            elif e["type"] == "Retire":
                shards.pop(e["shard"], None)
        return shards

    def steps_run(self, shard):
        """Every step taken on a shard, including discarded and superseded ones."""
        return sum(e["type"] in ("Round", "Discard") and e["shard"] == shard for e in self.log)

    def synthetic_runs(self):
        return sum(e["type"] == "Synthetic" for e in self.log)

    def epsilon(self, extra_steps=0, shard=None, extra_synthetic=0):
        shards = [shard] if shard is not None else range(self.contract["training"]["shards"])
        return max(model_epsilon(self.contract, self.steps_run(s) + extra_steps,
                                 self.synthetic_runs() + extra_synthetic) for s in shards)

    def auditor_epsilon(self):
        worst = max((p.participations() for p in self.providers.values()), default=0)
        return auditor_epsilon(self.contract, worst, self.synthetic_runs())

    def weights(self, shard, round_no):
        if round_no == 0:
            return [0.0] * dimension(self.contract)
        return self.store.get("weights", f"{shard}/{round_no}")

    # --- Training

    def _fresh_head(self):
        head, bits = self.manager.latest()
        if self.clock() - head["issuedAt"] > self.contract["consent"]["maxListAgeSeconds"] / 2:
            self.manager.publish()
            head, bits = self.manager.latest()
        check_head(head, bits, self.contract["consentManager"]["key"], self.clock(),
                   self.contract["consent"]["maxListAgeSeconds"])
        return head, bits

    def _collect(self, ask, expected, head):
        """Get every provider's update and refuse the step unless all receipts hold."""
        receipts, payloads = [], {}
        for name, provider in sorted(self.providers.items()):
            receipt, masked = ask(provider)
            key = next(p["key"] for p in self.contract["providers"] if p["id"] == name)
            want = {"provider": name, "contract": contract_hash(self.contract),
                    "headSeq": head["seq"], "headHash": digest(head), "update": sha(masked),
                    **expected}
            if not verify(key, receipt) or any(receipt.get(k) != v for k, v in want.items()):
                raise TrainingError(f"receipt from {name} does not hold")
            receipts.append(receipt)
            payloads[name] = b64(masked)
        if self.manager.latest()[0]["seq"] != head["seq"]:
            raise TrainingError("a consent changed while this batch was running")
        return receipts, payloads

    @staticmethod
    def _sum(payloads):
        total = sum(np.frombuffer(unb64(p), dtype="<u8") for p in payloads.values())
        return total.astype(np.int64)

    def _round(self, shard, round_no):
        t = self.contract["training"]
        cap = self.contract["privacy"]["epsilonCap"]
        if self.epsilon(extra_steps=1, shard=shard) > cap:
            raise BudgetExhausted(f"shard {shard} would pass epsilon {cap}")
        gen = sum(e["type"] in ("Round", "Discard") and e["shard"] == shard
                  and e["round"] == round_no for e in self.log)
        before = self.weights(shard, round_no - 1)
        head, bits = self._fresh_head()
        where = {"shard": shard, "round": round_no, "gen": gen}
        try:
            receipts, payloads = self._collect(
                lambda p: p.contribute(shard, round_no, gen, before, head, bits),
                {**where, "weightsIn": weights_hash(before)}, head)
        except Exception as error:
            # The noise of a failed step may have been seen, so it still costs privacy.
            self._append({"type": "Discard", **where, "reason": str(error)[:200]})
            raise
        after = apply_update(before, self._sum(payloads).tolist(), t)
        entry = self._append({
            "type": "Round", **where, "weightsIn": weights_hash(before),
            "weightsOut": weights_hash(after), "receipts": receipts})
        self.store.put("payload", entry["index"], payloads)
        self.store.put("weights", f"{shard}/{round_no}", after)

    def train(self, progress=None):
        """Run every missing round of every live shard. Safe to call again after a stop."""
        total = self.contract["training"]["rounds"]
        for shard, done in self.lineage().items():
            round_no = max(done, default=0) + 1
            failures = 0
            while round_no <= total:
                try:
                    self._round(shard, round_no)
                except BudgetExhausted:
                    raise
                except TrainingError:
                    failures += 1
                    if failures == 3:
                        raise
                    continue
                failures = 0
                round_no += 1
                if progress:
                    progress(shard, round_no - 1, total)

    def synthesise(self, seed=0):
        """Publish one differentially private table set and rows sampled from it."""
        cap = self.contract["privacy"]["epsilonCap"]
        if self.epsilon(extra_synthetic=1) > cap:
            raise BudgetExhausted(f"a synthetic release would pass epsilon {cap}")
        run = self.synthetic_runs()
        head, bits = self._fresh_head()
        receipts, payloads = self._collect(
            lambda p: p.synthesise(run, head, bits), {"run": run}, head)
        counts = self._sum(payloads) / self.contract["training"]["fixedPoint"]
        entry = self._append({"type": "Synthetic", "run": run, "receipts": receipts,
                              "tables": weights_hash(counts)})
        self.store.put("payload", entry["index"], payloads)
        rows = sample_rows(counts, self.contract, seed)
        self.store.put("synthetic", "rows", rows)
        return rows

    # --- Release and revocation

    def blockers(self):
        """Batches behind the current model or synthetic set that a revocation has reached."""
        _, bits = self.manager.latest()
        bad = {}
        for shard, rounds in self.lineage().items():
            keys = [f"{shard}/{r}/{e['gen']}" for r, e in rounds.items()]
            hit = {k for p in self.providers.values() for k in p.tainted(keys, bits)}
            if hit:
                bad[str(shard)] = sorted(int(k.split("/")[1]) for k in hit)
        live = self.live_synthetic()
        if live and any(p.tainted([f"synthetic/{live['run']}"], bits)
                        for p in self.providers.values()):
            bad["synthetic"] = [live["run"]]
        return bad

    def live_synthetic(self):
        live = None
        for e in self.log:
            if e["type"] == "Synthetic":
                live = e
            elif e["type"] == "SyntheticWithdrawn":
                live = None
        return live

    def release(self):
        rounds = self.contract["training"]["rounds"]
        lineage = self.lineage()
        if not lineage or any(len(done) != rounds for done in lineage.values()):
            raise TrainingError("there is no complete model to release")
        if self.blockers():
            raise TrainingError("a revoked consent is still in this model")
        models = {str(s): self.weights(s, rounds) for s in lineage}
        scores = {n: p.evaluate(list(models.values())) for n, p in self.providers.items()}
        scores = {n: v for n, v in scores.items() if v}
        people = sum(n for _, n in scores.values())
        self.store.put("served", "models", models)
        return self._append({
            "type": "Release", "models": {s: weights_hash(w) for s, w in models.items()},
            "headSeq": self.manager.latest()[0]["seq"], "epsilon": round(self.epsilon(), 6),
            "auc": round(sum(a * n for a, n in scores.values()) / people, 4) if people else None})

    def last_release(self):
        return next((e for e in reversed(self.log) if e["type"] == "Release"), None)

    def model(self):
        """The weights that may be used right now: released shards with no revoked consent."""
        bad = self.blockers()
        served = self.store.get("served", "models", {})
        clean = {s: w for s, w in served.items() if s not in bad}
        if not clean:
            raise TrainingError("no model may be served right now")
        return clean

    def react(self):
        """Erase ended consents and take what they reached out of use, without retraining.

        The other shards keep serving, which costs no privacy budget. Returns the number
        of records erased and the affected parts.
        """
        head, bits = self._fresh_head()
        erased = sum(p.erase_ended(head, bits) for p in self.providers.values())
        bad = self.blockers()
        served = self.store.get("served", "models", {})
        paused = sorted(s for s in served if s in bad)
        seq = head["seq"]
        if paused:
            self._append({"type": "Pause", "shards": [int(s) for s in paused], "headSeq": seq})
            self.store.put("served", "models", {s: w for s, w in served.items() if s not in bad})
        if "synthetic" in bad:
            index = self.live_synthetic()["index"]
            self._append({"type": "SyntheticWithdrawn", "headSeq": seq})
            self.store.delete("payload", index)
            self.store.delete("synthetic", "rows")
        return erased, bad

    def remediate(self, progress=None):
        """React, then rebuild only what ended consents touched, and release again.

        A shard goes back to the checkpoint before the person's first batch and is trained
        again with fresh noise. Reusing the old noise would let anyone subtract the two
        models and read off that person's gradient. If the privacy budget cannot pay for
        the new steps, the shard is dropped instead.
        """
        erased, bad = self.react()
        head = self.manager.latest()[0]
        rounds = self.contract["training"]["rounds"]
        report = {"erased": erased, "rebuilt": {}, "retired": [], "synthetic": None}
        for shard in [int(s) for s in bad if s != "synthetic"]:
            first = min(bad[str(shard)])
            again = rounds - first + 1
            old = [e for r, e in self.lineage()[shard].items() if r >= first]
            affordable = (self.epsilon(extra_steps=again, shard=shard)
                          <= self.contract["privacy"]["epsilonCap"])
            if affordable:
                self._append({"type": "Rollback", "shard": shard, "toRound": first - 1,
                              "headSeq": head["seq"]})
                report["rebuilt"][str(shard)] = again
            else:
                old = list(self.lineage()[shard].values())
                self._append({"type": "Retire", "shard": shard, "headSeq": head["seq"],
                              "reason": "privacy budget"})
                report["retired"].append(shard)
            for e in old:  # keep the hashes in the log, erase the updates themselves
                self.store.delete("payload", e["index"])
                self.store.delete("weights", f"{shard}/{e['round']}")
        self.train(progress)
        if self.lineage() and (bad or self.last_release() is None):
            self.release()
        if self.synthetic_runs() and not self.live_synthetic():
            try:
                self.synthesise()
                report["synthetic"] = "replaced"
            except BudgetExhausted:
                report["synthetic"] = "withdrawn"
        return report


def apply_update(weights, total, training):
    """One step in plain doubles, written so the auditor's copy gives identical bits."""
    keep = 1.0 - training["learningRate"] * training["l2"]
    step = training["learningRate"] / (training["lotSize"] * training["fixedPoint"])
    return [keep * w - step * g for w, g in zip(weights, total)]


def sample_rows(counts, contract, seed):
    """Draw synthetic rows: a label, then each feature given the label."""
    rng = np.random.default_rng(seed)
    bins, n = contract["synthetic"]["bins"], contract["synthetic"]["rows"]
    labels = np.maximum(counts[:2], 1e-9)
    y = rng.choice(2, size=n, p=labels / labels.sum())
    rows = [{contract["label"]["name"]: int(v)} for v in y]
    at = 2
    for f in contract["features"]:
        width = len(f.get("values", range(bins)))
        table = np.maximum(counts[at:at + 2 * width].reshape(2, width), 0) + 1e-9
        at += 2 * width
        for label in (0, 1):
            where = np.flatnonzero(y == label)
            picks = rng.choice(width, size=len(where), p=table[label] / table[label].sum())
            for i, b in zip(where, picks):
                if "values" in f:
                    rows[i][f["name"]] = f["values"][b]
                else:
                    lo, hi = f["min"], f["max"]
                    if f.get("log"):
                        lo, hi = np.log1p(lo), np.log1p(hi)
                    v = lo + (hi - lo) * (b + rng.random()) / bins
                    rows[i][f["name"]] = round(float(np.expm1(v) if f.get("log") else v), 4)
    return rows
