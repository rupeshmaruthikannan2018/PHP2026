"""The training data consumer's side: runs rounds, keeps the log, gates every release.

It only ever sees masked, noisy updates and signed receipts, never a record.
"""

import secrets

import numpy as np

from .bundle import step_key
from .consent import check_head
from .contract import check_contract, contract_hash
from .crypto import Signer, b64, digest, sha, unb64, verify, weights_hash
from .models import initial
from .privacy import model_epsilon
from .provider import ProviderError, featurise, score, valid_value


class TrainingError(Exception):
    pass


class Offline(Exception):
    """A party did not answer."""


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
        self.auditor = None
        self.providers = {}
        self.away = set()
        self._tainted = {}

    def connect(self, manager, providers, auditor):
        self.manager = manager
        self.providers = {p.name: p for p in providers}
        self.auditor = auditor
        pending = self.store.get("pending", "0")
        if pending:  # we stopped between registering an entry and saving it
            self._save(pending)

    def start(self, contract):
        check_contract(contract)
        if self.log:
            raise TrainingError("this coordinator already has a contract")
        self.contract = contract
        self.store.put("meta", "contract", contract)
        self._append({"type": "Start", "contract": contract_hash(contract)})

    # --- The log

    def _append(self, body, seq=None, payloads=None, weights=None, served=None, drop=()):
        """Sign an entry, have the consent manager register it, then save it.

        `served` is the model in use from this entry on, and `drop` lists what it removes.
        They are saved with the entry, so a sudden stop cannot separate them.
        Returns None if it relied on list `seq` and a newer withdrawal list came first.
        """
        entry = self.signer.sign({
            "index": len(self.log), "prev": digest(self.log[-1]) if self.log else None,
            "at": self.clock(), **body})
        pending = {"entry": entry, "seq": seq, "payloads": payloads, "weights": weights,
                   "served": served, "drop": [list(d) for d in drop]}
        self.store.put("pending", "0", pending)
        return self._save(pending)

    def _save(self, pending):
        entry = pending["entry"]
        if not self.manager.record(entry["index"] + 1, digest(entry), pending["seq"]):
            self.store.delete("pending", "0")
            return None
        with self.store.together():
            if pending["payloads"]:
                self.store.put("payload", entry["index"], pending["payloads"])
            if pending["weights"]:
                self.store.put("weights", f"{entry['shard']}/{entry['round']}", pending["weights"])
            if pending.get("served") is not None:
                self.store.put("served", "models", pending["served"])
            for kind, key in pending.get("drop", ()):
                self.store.delete(kind, key)
            self.store.put("log", entry["index"], entry)
            self.store.delete("pending", "0")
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
        return sum(e["type"] in ("Synthetic", "SyntheticDiscard") for e in self.log)

    def epsilon(self, extra_steps=0, shard=None, extra_synthetic=0):
        shards = [shard] if shard is not None else range(self.contract["training"]["shards"])
        return max(model_epsilon(self.contract, self.steps_run(s) + extra_steps,
                                 self.synthetic_runs() + extra_synthetic) for s in shards)

    def weights(self, shard, round_no):
        if round_no == 0:
            return initial(self.contract)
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

    def present(self):
        """Providers to use now. One that stopped answering is tried again each time."""
        for name in sorted(self.away):
            try:
                self.providers[name].ping()
                self.away.discard(name)
            except Offline:
                pass
        names = sorted(set(self.providers) - self.away)
        if len(names) < self.contract["training"]["minProviders"]:
            raise TrainingError("too few providers are online: " + (", ".join(names) or "none"))
        return names

    def _collect(self, ask, expected, head, names):
        """Get every participant's update and refuse the step unless all receipts hold."""
        receipts, payloads = [], {}
        for name in names:
            try:
                receipt, masked = ask(self.providers[name])
            except Offline as error:
                self.away.add(name)
                raise TrainingError(f"{name} went offline") from error
            except ProviderError as error:  # for example a step cut off by a sudden stop
                raise TrainingError(f"{name} refused: {error}") from error
            key = next(p["key"] for p in self.contract["providers"] if p["id"] == name)
            want = {"provider": name, "contract": contract_hash(self.contract),
                    "headSeq": head["seq"], "headHash": digest(head), "update": sha(masked),
                    "participants": names, **expected}
            if not verify(key, receipt) or any(receipt.get(k) != v for k, v in want.items()):
                raise TrainingError(f"receipt from {name} does not hold")
            receipts.append(receipt)
            payloads[name] = b64(masked)
        return receipts, payloads

    @staticmethod
    def _sum(payloads):
        total = sum(np.frombuffer(unb64(p), dtype="<u8") for p in payloads.values())
        return total.astype(np.int64)

    def _round(self, shard, round_no):
        t = self.contract["training"]
        self._not_held()
        cap = self.contract["privacy"]["epsilonCap"]
        if self.epsilon(extra_steps=1, shard=shard) > cap:
            raise BudgetExhausted(f"shard {shard} would pass epsilon {cap}")
        gen = sum(e["type"] in ("Round", "Discard") and e["shard"] == shard
                  and e["round"] == round_no for e in self.log)
        before = self.weights(shard, round_no - 1)
        names = self.present()
        head, bits = self._fresh_head()
        where = {"shard": shard, "round": round_no, "gen": gen}
        try:
            receipts, payloads = self._collect(
                lambda p: p.contribute(shard, round_no, gen, before, head, bits, names),
                {**where, "weightsIn": weights_hash(before)}, head, names)
            after = apply_update(before, self._sum(payloads).tolist(), t)
            saved = self._append(
                {"type": "Round", **where, "weightsIn": weights_hash(before),
                 "weightsOut": weights_hash(after), "receipts": receipts},
                head["seq"], payloads, after)
            if saved is None:
                raise TrainingError("a consent changed while this batch was running")
        except Exception as error:
            # The noise of a failed step may have been seen, so it still costs privacy.
            self._append({"type": "Discard", **where, "reason": str(error)[:200]})
            raise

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
        run, names = self.synthetic_runs(), self.present()
        head, bits = self._fresh_head()
        try:
            receipts, payloads = self._collect(
                lambda p: p.synthesise(run, head, bits, names), {"run": run}, head, names)
            counts = self._sum(payloads)
            entry = self._append({"type": "Synthetic", "run": run, "receipts": receipts,
                                  "tables": weights_hash(counts)}, head["seq"], payloads)
            if entry is None:
                raise TrainingError("a consent changed while the tables were being made")
        except Exception as error:
            self._append({"type": "SyntheticDiscard", "run": run, "reason": str(error)[:200]})
            raise
        return self._publish_rows(entry, seed)

    def _publish_rows(self, entry, seed=0):
        problems = self._inspect([entry])
        if problems:
            self._withdraw_synthetic(self.manager.latest()[0]["seq"])
            raise TrainingError("the auditor found a problem: " + problems[0])
        counts = self._sum(self.store.get("payload", entry["index"]))
        rows = sample_rows(counts.astype(float), self.contract, seed)
        self.store.put("synthetic", "rows", rows)
        return rows

    def recover(self):
        """Finish what a sudden stop cut off, before anything else is done."""
        self.react()
        live = self.live_synthetic()
        if live and self.store.get("synthetic", "rows") is None:
            self._publish_rows(live)

    def _inspect(self, entries):
        """Have the independent auditor redo these steps."""
        payloads = {str(e["index"]): self.store.get("payload", e["index"]) for e in entries}
        weights = {str(e["index"]): self.weights(e["shard"], e["round"] - 1)
                   for e in entries if e["type"] == "Round"}
        try:
            return self.auditor.inspect(self.contract, entries, payloads, weights, *self._fresh_head())
        except Offline as error:
            raise TrainingError(f"{error}, and nothing is released without an inspection") from error

    # --- Release and revocation

    def _not_held(self):
        if self.store.get("meta", "held"):
            raise TrainingError("this project was restored from a backup, so first confirm that later withdrawals are in it")

    def forget_answers(self):
        """Ask the providers again. Needed after a consent was replaced, not withdrawn."""
        self._tainted.clear()

    def blockers(self):
        """Batches behind the current model or synthetic set that a revocation has reached.

        Raises Offline if a provider that must be asked does not answer.
        """
        head, bits = self.manager.latest()
        hit = set()
        for name, provider in self.providers.items():
            keys = self._steps_with(name)
            question = [head["listHash"], keys]
            if self._tainted.get(name, [None])[0] != question:
                self._tainted[name] = [question, provider.tainted(keys, bits)]
            hit.update(self._tainted[name][1])
        return self._by_part(hit)

    def lapsed(self):
        """Like `blockers`, for consents that ran out. They may stay in the model in use, not in a new one."""
        if self.contract["consent"].get("afterExpiry", "leave") != "leave":
            return {}
        return self._by_part({k for name, p in self.providers.items() for k in p.lapsed(self._steps_with(name))})

    def _steps_with(self, provider):
        """The steps behind the current model and synthetic set in which this provider took part."""
        live = self.live_synthetic()
        steps = [e for done in self.lineage().values() for e in done.values()] + ([live] if live else [])
        return sorted(step_key(e) for e in steps if any(r["provider"] == provider for r in e["receipts"]))

    def _by_part(self, hit):
        bad = {}
        for key in hit:
            if key.startswith("synthetic/"):
                bad["synthetic"] = [int(key.split("/")[1])]
            else:
                shard, round_no, _ = key.split("/")
                bad.setdefault(shard, []).append(int(round_no))
        return {k: sorted(v) for k, v in sorted(bad.items())}

    def live_synthetic(self):
        live = None
        for e in self.log:
            if e["type"] == "Synthetic":
                live = e
            elif e["type"] == "SyntheticWithdrawn":
                live = None
        return live

    def release(self):
        self._not_held()
        rounds = self.contract["training"]["rounds"]
        lineage = self.lineage()
        if not lineage or any(len(done) != rounds for done in lineage.values()):
            raise TrainingError("there is no complete model to release")
        head = self._fresh_head()[0]
        if self.blockers():
            raise TrainingError("a revoked consent is still in this model")
        if self.lapsed():
            raise TrainingError("a consent in this model has run out, so it must be rebuilt before a new release")
        problems = self._inspect([e for done in lineage.values() for e in done.values()])
        if problems:
            raise TrainingError("the auditor found a problem: " + problems[0])
        models = {str(s): self.weights(s, rounds) for s in lineage}
        scores, receipts = self._scores(list(models.values()))
        groups = {k: v for k, v in scores.items() if k != "all"}
        released = self._append({
            "type": "Release", "models": {s: weights_hash(w) for s, w in models.items()},
            "headSeq": head["seq"], "epsilon": round(self.epsilon(), 6),
            "scoring": receipts, "auc": scores.get("all"), "groups": groups, "fair": self._fair(groups)}, head["seq"], served=models)
        if released is None:
            raise TrainingError("a consent changed during the release")
        return released

    def _scores(self, models):
        """Average each provider's scores, weighted by how many people it tested. Also their receipts."""
        sums, receipts, (head, bits) = {}, [], self._fresh_head()
        key = f"scoring/{len(self.log)}-{secrets.token_hex(3)}"  # a failed release must not share it
        for name in self.present():
            found, receipt = self.providers[name].evaluate(models, key, head, bits)
            provider = next(p["key"] for p in self.contract["providers"] if p["id"] == name)
            if not verify(provider, receipt) or receipt["step"] != key:
                raise TrainingError(f"the scoring receipt from {name} does not hold")
            receipts.append(receipt)
            for group, (value, people) in found.items():
                total = sums.setdefault(group, [0.0, 0])
                total[0] += value * people
                total[1] += people
        return {g: round(total / people, 4) for g, (total, people) in sums.items()}, receipts

    def _fair(self, groups):
        """Does any feature's best and worst group differ by more than the contract allows?"""
        by_feature = {}
        for name, value in groups.items():
            by_feature.setdefault(name.split(":")[0], []).append(value)
        return all(max(v) - min(v) <= self.contract["fairness"]["maxGap"]
                   for v in by_feature.values())

    def last_release(self):
        return next((e for e in reversed(self.log) if e["type"] == "Release"), None)

    def unapproved(self):
        """The newest release if the contract wants a second person's yes and it has none."""
        release = self.last_release()
        if not release or not self.contract.get("release", {}).get("approval"):
            return None
        mark = digest(release)
        if any(e["type"] == "Approval" and e["releaseHash"] == mark for e in self.log[release["index"]:]):
            return None
        return {"index": release["index"], "hash": mark, "at": release["at"], "auc": release["auc"], "epsilon": release["epsilon"]}

    def approve(self, index, rules, by):
        """Log a reviewer's yes. `by` is a colleague's ID, since names do not belong in evidence."""
        release = self.log[index]
        self._append({"type": "Approval", "release": index, "releaseHash": digest(release), "rules": rules, "by": by})

    def model(self):
        """The weights that may be used right now: released shards with no revoked consent."""
        self._not_held()
        try:
            bad = self.blockers()
        except Offline as error:
            raise TrainingError("cannot confirm the consents behind the model") from error
        served = self.store.get("served", "models", {})
        clean = {s: w for s, w in served.items() if s not in bad}
        if clean and self.unapproved():
            raise TrainingError("a colleague has to approve this model before it is used")
        if not clean:
            raise TrainingError("no model may be served right now")
        return clean

    def answer(self, values):
        """Ask the model about one person. Refused when a consent behind every part has ended.

        The signed answer names the release, so it can be traced to the consents. It is not stored.
        """
        for f in self.contract["features"]:
            if values.get(f["name"]) is not None and not valid_value(values[f["name"]], f):
                raise TrainingError(f"please check the value for {f['name']}")
        values = {f["name"]: values.get(f["name"]) for f in self.contract["features"]}
        if all(v is None for v in values.values()):
            raise TrainingError("please give at least one value")
        models = self.model()
        x = np.array([featurise(values, self.contract)])
        return self.signer.sign({
            "type": "Answer", "contract": contract_hash(self.contract), "release": self.last_release()["index"],
            "models": {s: weights_hash(w) for s, w in models.items()}, "values": values,
            "score": round(float(score(self.contract["model"], list(models.values()), x)[0]), 4), "at": self.clock()})

    def react(self):
        """Take ended consents, and whatever they reached, out of use without retraining.

        The other shards keep serving, which costs no privacy budget. Returns the number
        of records taken out and the affected parts. If a provider cannot be asked, every
        part is paused, because nobody can say which ones are affected.
        """
        head, bits = self._fresh_head()
        served = self.store.get("served", "models", {})
        erased, unreachable = 0, None
        for name, provider in self.providers.items():
            try:
                erased += provider.erase_ended(head, bits)
            except Offline:
                unreachable = name
        try:
            bad = self.blockers()
            paused = sorted(s for s in served if s in bad)
        except Offline:
            bad, paused = {}, sorted(served)
        if paused:
            self._append({"type": "Pause", "shards": [int(s) for s in paused],
                          "headSeq": head["seq"]},
                         served={s: w for s, w in served.items() if s not in paused})
        if "synthetic" in bad:
            self._withdraw_synthetic(head["seq"])
        if unreachable and paused:
            raise TrainingError(f"{unreachable} is offline, so the model is paused")
        return erased, bad

    def _withdraw_synthetic(self, seq):
        index = self.live_synthetic()["index"]
        self._append({"type": "SyntheticWithdrawn", "headSeq": seq},
                     drop=[("payload", index), ("synthetic", "rows")])

    def plan(self):
        """What a rebuild would redo and cost, before anyone starts it."""
        rounds, cap = self.contract["training"]["rounds"], self.contract["privacy"]["epsilonCap"]
        blockers = self._to_rebuild(self.blockers())
        steps = {int(s): rounds - min(bad) + 1 for s, bad in blockers.items() if s != "synthetic"}
        dropped = [s for s, again in steps.items() if self.epsilon(again, s) > cap]
        kept = [s for s in self.lineage() if s not in dropped]
        redo = int("synthetic" in blockers or bool(self.synthetic_runs() and not self.live_synthetic()))
        after = [max((self.epsilon(steps.get(s, 0), s, extra) for s in kept), default=0.0)
                 for extra in (redo, 0)]
        return {"steps": sum(v for s, v in steps.items() if s in kept), "drops": dropped,
                "epsilonAfter": after[0] if after[0] <= cap else after[1]}

    def _to_rebuild(self, bad):
        """A new release may hold no consent that ran out, so those parts are rebuilt with the withdrawn ones."""
        served = self.store.get("served", "models", {})
        if bad or {int(s) for s in served} != set(self.lineage()):
            for part, steps in self.lapsed().items():
                bad = {**bad, part: sorted({*bad.get(part, []), *steps})}
        return bad

    def can_start_over(self):
        rounds, cap = self.contract["training"]["rounds"], self.contract["privacy"]["epsilonCap"]
        again = int(self.synthetic_runs() > 0)
        return bool(self.lineage()) and all(self.epsilon(rounds, s, again) <= cap for s in self.lineage())

    def _start_over(self, seq):
        if not self.can_start_over():
            raise TrainingError("the privacy limit does not allow training everyone again")
        served = self.store.get("served", "models", {})
        if served:  # says when it stopped, so an interrupted run is finished later
            self._append({"type": "Pause", "shards": sorted(int(s) for s in served), "headSeq": seq},
                         served={})
        if self.live_synthetic():
            self._withdraw_synthetic(seq)
        return {str(s): [1] for s, done in self.lineage().items() if done}

    def remediate(self, progress=None, everyone=False):
        """React, then rebuild only what ended consents touched, and release again.

        A shard goes back to the checkpoint before the person's first batch and is trained
        again with fresh noise. Reusing the old noise would let anyone subtract the two
        models and read off that person's gradient. If the privacy budget cannot pay for
        the new steps, the shard is dropped instead.

        With `everyone`, every shard starts again, so that people who joined and values that
        were corrected since then count too. It is refused if the budget is too small.
        """
        erased, bad = self.react()
        head = self.manager.latest()[0]
        rounds = self.contract["training"]["rounds"]
        if everyone:
            bad = self._start_over(head["seq"])
        else:
            bad = self._to_rebuild(bad)
            served = self.store.get("served", "models", {})
            also = sorted(s for s in served if s in bad)
            if also:
                self._append({"type": "Pause", "shards": [int(s) for s in also], "headSeq": head["seq"], "reason": "ended"},
                             served={s: w for s, w in served.items() if s not in also})
            if "synthetic" in bad and self.live_synthetic():
                self._withdraw_synthetic(head["seq"])
        report = {"erased": erased, "rebuilt": {}, "retired": [], "synthetic": None}
        for shard in [int(s) for s in bad if s != "synthetic"]:
            first = min(bad[str(shard)])
            again = rounds - first + 1
            old = [e for r, e in self.lineage()[shard].items() if r >= first]
            affordable = (self.epsilon(extra_steps=again, shard=shard)
                          <= self.contract["privacy"]["epsilonCap"])
            if not affordable:
                old = list(self.lineage()[shard].values())
            # Keep the hashes in the log, erase the updates themselves.
            drop = [d for e in old for d in (("payload", e["index"]), ("weights", f"{shard}/{e['round']}"))]
            if affordable:
                self._append({"type": "Rollback", "shard": shard, "toRound": first - 1,
                              "headSeq": head["seq"]}, drop=drop)
                report["rebuilt"][str(shard)] = again
            else:
                self._append({"type": "Retire", "shard": shard, "headSeq": head["seq"],
                              "reason": "privacy budget"}, drop=drop)
                report["retired"].append(shard)
        self.train(progress)
        served = self.store.get("served", "models", {})
        if self.lineage() and {int(s) for s in served} != set(self.lineage()):
            self.release()
        if self.synthetic_runs() and not self.live_synthetic():
            try:
                try:
                    self.synthesise()
                except BudgetExhausted:
                    raise
                except TrainingError:  # a set cut off by a sudden stop cannot be used, the next can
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
