"""A training data provider: a hospital or bank that never lets raw records out."""

import json
import math
import re
import secrets
import time

import numpy as np
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .consent import check_head, is_revoked, refusal
from .contract import check_contract, contract_hash
from .crypto import (
    MaskKey,
    Signer,
    b64,
    canonical,
    digest,
    discrete_gaussian,
    leaf_hash,
    lot,
    merkle_proof,
    merkle_root,
    prf,
    seal,
    sha,
    unb64,
    uniform64,
    verify,
    weights_hash,
)
from .models import feature_count, gradients, predict
from .redact import redact, residue

HOLDOUT_SHARE = 0.2


class ProviderError(Exception):
    pass


def shard_of(contract_id, unit, shards):
    """Public and fixed, so anyone can check that a person stayed in one shard."""
    return int(digest(["shard", contract_id, unit])[:8], 16) % shards


def featurise(record, contract):
    """Bounded features from public ranges in the contract. No statistic of the data is used."""
    row = [1.0]
    for f in contract["features"]:
        value = record.get(f["name"])
        if "values" in f:
            row += [1.0 if value == v else 0.0 for v in f["values"]]
        elif value is None:
            row.append(0.0)
        else:
            v, lo, hi = float(value), f["min"], f["max"]
            if f.get("log"):
                v, lo, hi = math.log1p(max(v, 0.0)), math.log1p(lo), math.log1p(hi)
            row.append(2 * (min(max(v, lo), hi) - lo) / (hi - lo) - 1)
    return row


def bin_of(value, feature, bins):
    if "values" in feature:
        return feature["values"].index(value) if value in feature["values"] else None
    if value is None:
        return None
    v, lo, hi = float(value), feature["min"], feature["max"]
    if feature.get("log"):
        v, lo, hi = math.log1p(max(v, 0.0)), math.log1p(lo), math.log1p(hi)
    return min(bins - 1, int((min(max(v, lo), hi) - lo) / (hi - lo) * bins))


class Provider:
    def __init__(self, name, store, clock=time.time):
        self.name = name
        self.store = store
        self.clock = clock
        keys = store.get("meta", "keys")
        if keys is None:
            keys = {"sign": Signer().private_bytes.hex(), "mask": MaskKey().private_bytes.hex(),
                    "wrap": secrets.token_hex(32), "noise": secrets.token_hex(32)}
            store.put("meta", "keys", keys)
        self.signer = Signer(bytes.fromhex(keys["sign"]))
        self.mask = MaskKey(bytes.fromhex(keys["mask"]))
        self._wrap = AESGCM(bytes.fromhex(keys["wrap"]))
        self._noise = bytes.fromhex(keys["noise"])
        self.contract = store.get("meta", "contract")
        self.contract_hash = contract_hash(self.contract) if self.contract else None
        self._artefacts = store.all("artefact")
        self._leaves = store.all("leaves")
        self._uses = {}  # {person: the training steps they were in}
        for step, leaves in self._leaves.items():
            self._count(step, leaves)
        self._last_seq = store.get("meta", "lastSeq", -1)
        self._cache = None

    @property
    def public(self):
        return self.signer.public

    def identity(self):
        return {"id": self.name, "key": self.signer.public, "maskKey": self.mask.public,
                "noiseCommitment": prf(self._noise, "commitment").hex()}

    def sign_terms(self, terms):
        if self.contract or self.identity() not in terms["providers"]:
            raise ProviderError("these terms do not name us, or we already have a contract")
        return self.signer.sign_detached(terms)

    def accept(self, contract):
        check_contract(contract)
        if self.contract and self.contract_hash != contract_hash(contract):
            raise ProviderError("we already work under another contract")
        if self.identity() not in contract["providers"]:
            raise ProviderError("this contract does not name us")
        self.contract = contract
        self.contract_hash = contract_hash(contract)
        self.store.put("meta", "contract", contract)

    # --- Ingestion: consent first, then redaction, then encryption

    def ingest(self, rows, head, bits):
        """Take in {identity, record, note, consent} rows and return an intake report.

        Nothing about a refused row is stored, only the reason count.
        """
        report = self.store.get("meta", "intake", {
            "received": 0, "admitted": 0, "refused": {}, "masked": {}})
        self._check_head(head, bits)
        report["received"] += len(rows)
        vault, artefacts = [], []
        for row in rows:
            reason = self._consent_refusal(row["consent"], bits, "federated")
            if reason is None:
                clean, masked, reason = self._clean(row)
                for kind, n in masked.items():
                    report["masked"][kind] = report["masked"].get(kind, 0) + n
            if reason:
                report["refused"][reason] = report["refused"].get(reason, 0) + 1
                continue
            unit = row["consent"]["principal"]["ref"]
            vault.append((unit, self._seal(unit, row["consent"]["consentId"], clean)))
            artefacts.append((unit, row["consent"]))
        report["admitted"] += len(vault)
        with self.store.together():
            self.store.put_many("vault", vault)
            self.store.put_many("artefact", artefacts)
            self.store.put("meta", "intake", report)
        self._artefacts.update(artefacts)
        self._cache = None
        return report

    def replace_consent(self, consent, head, bits):
        """Put a person's record under the new version of their consent."""
        self._check_head(head, bits)
        reason = self._consent_refusal(consent, bits, "federated")
        unit = (consent or {}).get("principal", {}).get("ref")
        row = self.store.get("vault", unit) if unit else None
        if reason or row is None or consent["replaces"] != row["consentId"]:
            raise ProviderError(f"the new consent cannot be used: {reason or 'nothing to replace'}")
        with self.store.together():
            self.store.put("vault", unit, self._seal(unit, consent["consentId"], self._open(unit, row)))
            self.store.put("artefact", unit, consent)
        self._artefacts[unit] = consent
        self._cache = None

    def _consent_refusal(self, artefact, bits, use):
        if artefact is None:
            return "no consent"
        if not verify(self.contract["consentManager"]["key"], artefact):
            return "bad signature"
        if is_revoked(bits, artefact["statusIndex"]):
            return "revoked"
        return refusal(artefact, self.contract, self.name, self.clock(), use)

    def _clean(self, row):
        """Drop identity fields, mask the note, and keep only what the contract lists."""
        note, masked = redact(row.get("note", ""), row["identity"], self.contract.get("masks", ()))
        if residue(note):
            return None, masked, "quarantined"
        record = {}
        for f in [*self.contract["features"], self.contract["label"]]:
            if "fromNote" in f:
                found = re.search(f["fromNote"], note)
                record[f["name"]] = float(found.group(1)) if found else None
            else:
                record[f["name"]] = row["record"].get(f["name"])
        if record[self.contract["label"]["name"]] not in (0, 1):
            return None, masked, "no label"
        # Checked here too, so that text can never sit in a field meant for a number or a choice.
        if any(record[f["name"]] is not None and not valid_value(record[f["name"]], f) for f in self.contract["features"]):
            return None, masked, "bad value"
        return record, masked, None

    def new_wrap_key(self):
        """Replace the key that locks every record's own key. All of them, or none if we are stopped."""
        keys = self.store.get("meta", "keys")
        fresh, rows = secrets.token_bytes(32), []
        box = AESGCM(fresh)
        for unit, row in self.store.all("vault").items():
            nonce = secrets.token_bytes(12)
            aad = canonical([self.name, unit, row["consentId"]])
            rows.append((unit, {**row, "key": b64(nonce + box.encrypt(nonce, self._record_key(unit, row), aad))}))
        with self.store.together():
            self.store.put_many("vault", rows)
            self.store.put("meta", "keys", {**keys, "wrap": fresh.hex()})
        self._wrap = box
        return len(rows)

    def _seal(self, unit, consent_id, record):
        key, nonce, wrap_nonce = (secrets.token_bytes(n) for n in (32, 12, 12))
        aad = canonical([self.name, unit, consent_id])
        return {
            "consentId": consent_id,
            "data": b64(nonce + AESGCM(key).encrypt(nonce, canonical(record), aad)),
            "key": b64(wrap_nonce + self._wrap.encrypt(wrap_nonce, key, aad)),
            "commitment": prf(key, "record", record).hex(),
        }

    def _record_key(self, unit, row):
        wrapped = unb64(row["key"])
        return self._wrap.decrypt(
            wrapped[:12], wrapped[12:], canonical([self.name, unit, row["consentId"]]))

    def _open(self, unit, row):
        aad = canonical([self.name, unit, row["consentId"]])
        key, data = self._record_key(unit, row), unb64(row["data"])
        return json.loads(AESGCM(key).decrypt(data[:12], data[12:], aad))

    def _load(self):
        if self._cache is None:
            c = self.contract
            units, rows, labels, leaves, records = [], [], [], [], []
            for unit, row in self.store.all("vault").items():
                record = self._open(unit, row)
                units.append(unit)
                records.append(record)
                rows.append(featurise(record, c))
                labels.append(record[c["label"]["name"]])
                leaves.append({"unit": unit, "consentId": row["consentId"],
                               "consentHash": digest(self._artefacts[unit]),
                               "record": row["commitment"]})
            shards = np.array([shard_of(c["id"], u, c["training"]["shards"]) for u in units], dtype=int)
            holdout = np.array([int(digest(["holdout", c["id"], u])[:8], 16) / 2**32 < HOLDOUT_SHARE
                                for u in units], dtype=bool)
            self._cache = {
                "units": units, "records": records, "leaves": leaves,
                "x": np.array(rows, dtype=np.float64).reshape(-1, feature_count(c)),
                "y": np.array(labels, dtype=np.float64), "shard": shards, "holdout": holdout,
                "index": {u: i for i, u in enumerate(units)},
            }
        return self._cache

    # --- Training

    def _check_head(self, head, bits):
        check_head(head, bits, self.contract["consentManager"]["key"], self.clock(),
                   self.contract["consent"]["maxListAgeSeconds"])
        if head["seq"] < self._last_seq:
            raise ProviderError("status list went backwards")
        if head["seq"] > self._last_seq:
            self._last_seq = head["seq"]
            self.store.put("meta", "lastSeq", head["seq"])

    def _allowed(self, candidates, bits, use):
        """The consent gate, run on every batch. Signatures were checked at ingestion."""
        now = self.clock()
        data = self._load()
        keep = []
        for i in candidates:
            unit = data["units"][i]
            artefact = self._artefacts[unit]
            limit = artefact["permission"].get("maxUses")
            if use == "federated" and limit is not None and len(self._uses.get(unit, ())) >= limit:
                continue  # the person allowed only this many training steps
            if (not is_revoked(bits, artefact["statusIndex"])
                    and refusal(artefact, self.contract, self.name, now, "federated" if use == "scoring" else use) is None):
                keep.append(int(i))
        return keep

    def contribute(self, shard, round_no, gen, weights, head, bits, participants):
        """One differentially private, masked update and the signed receipt for its batch."""
        self._check_head(head, bits)
        key = f"{shard}/{round_no}/{gen}"
        self._claim(key, participants)
        data = self._load()
        seed = prf(self._noise, "sample", self.contract["id"], shard, round_no, gen)
        threshold = int(self.contract["privacy"]["sampleRate"] * 2.0**64)
        drawn = [i for i in np.flatnonzero((data["shard"] == shard) & ~data["holdout"])
                 if lot(seed, data["units"][i]) < threshold]
        batch = self._allowed(drawn, bits, "federated")
        masked = self._mask(self._update(batch, shard, round_no, gen, weights),
                            ["round", shard, round_no, gen], participants)
        return self._receipt("BatchReceipt", key, [data["leaves"][i] for i in batch], masked, head,
                             {"shard": shard, "round": round_no, "gen": gen,
                              "participants": participants,
                              "weightsIn": weights_hash(weights)}), masked

    def _claim(self, key, participants):
        if key in self._leaves:
            raise ProviderError("this step already ran; its noise must not be used twice")
        if self.name not in participants or participants != sorted(set(participants)):
            raise ProviderError("the list of participants is wrong")
        if len(participants) < self.contract["training"]["minProviders"]:
            raise ProviderError("too few providers to hide each one's update")
        self._leaves[key] = []  # used up from here on, even if the step fails
        self.store.put("leaves", key, [])

    def _update(self, batch, shard, round_no, gen, weights):
        data, p, scale = self._load(), self.contract["privacy"], self.contract["training"]["fixedPoint"]
        grads = gradients(self.contract["model"], weights, data["x"][batch], data["y"][batch])
        norms = np.linalg.norm(grads, axis=1)
        grads = grads * np.minimum(1.0, p["clip"] / np.maximum(norms, 1e-12))[:, None]
        # Cutting towards zero keeps each person's whole-number vector within the clip.
        whole = np.trunc(grads * scale).astype(np.int64).sum(axis=0)
        noise = discrete_gaussian(
            prf(self._noise, "noise", self.contract["id"], shard, round_no, gen),
            len(weights), p["noiseMultiplier"] * p["clip"] * scale)
        return whole + noise

    def _mask(self, whole, context, participants):
        """Pairwise masks that cancel only when every participant is summed."""
        total = whole.astype(np.uint64)
        for other in self.contract["providers"]:
            if other["id"] == self.name or other["id"] not in participants:
                continue
            pad = pair_pad(self.mask.shared(other["maskKey"]), self.contract_hash, context,
                           participants, len(whole))
            total = total + pad if self.name < other["id"] else total - pad
        return total.astype("<u8").tobytes()

    def _receipt(self, kind, key, leaves, masked, head, extra):
        receipt = self.signer.sign({
            "type": kind, "provider": self.name, "contract": self.contract_hash,
            "at": self.clock(), "headSeq": head["seq"], "headHash": digest(head),
            "batchRoot": merkle_root([leaf_hash(v) for v in leaves]).hex(),
            "update": sha(masked), **extra,
        })
        self.store.put("leaves", key, leaves)
        self._leaves[key] = leaves
        self._count(key, leaves)
        return receipt

    def _count(self, step, leaves):
        if not step.startswith(("synthetic/", "scoring/")):
            for leaf in leaves:
                self._uses.setdefault(leaf["unit"], []).append(step)

    def synthesise(self, run, head, bits, participants):
        """Noisy label-by-feature counts, from which synthetic rows are drawn.

        Each person adds one to one cell per table, so the L2 sensitivity is sqrt(tables).
        """
        self._check_head(head, bits)
        key = f"synthetic/{run}"
        self._claim(key, participants)
        data = self._load()
        batch = self._allowed(np.flatnonzero(~data["holdout"]), bits, "synthetic")
        whole = self._tables(batch) + discrete_gaussian(
            prf(self._noise, "synthetic", self.contract["id"], run),
            table_size(self.contract), synthetic_sigma(self.contract))
        masked = self._mask(whole, ["synthetic", run], participants)
        return self._receipt("SyntheticReceipt", key, [data["leaves"][i] for i in batch], masked,
                             head, {"run": run, "participants": participants}), masked

    def _tables(self, batch):
        data, c = self._load(), self.contract
        bins, label = c["synthetic"]["bins"], c["label"]["name"]
        parts = [np.zeros(2, dtype=np.int64)]
        for i in batch:
            parts[0][data["records"][i][label]] += 1
        for f in c["features"]:
            table = np.zeros((2, len(f.get("values", range(bins)))), dtype=np.int64)
            for i in batch:
                b = bin_of(data["records"][i][f["name"]], f, bins)
                if b is not None:
                    table[data["records"][i][label], b] += 1
            parts.append(table.ravel())
        return np.concatenate(parts)

    def evaluate(self, models, key, head, bits):
        """Scores of the averaged model on held-out people, overall and by group, with a signed receipt.

        Scoring uses their records too, so it passes the same consent check and is listed on their page.
        """
        self._check_head(head, bits)
        if not key.startswith("scoring/") or key in self._leaves:
            raise ProviderError("this scoring already ran")
        data, c = self._load(), self.contract
        test = np.array(self._allowed(np.flatnonzero(data["holdout"]), bits, "scoring"), dtype=int)
        leaves = [data["leaves"][i] for i in test]
        receipt = self.signer.sign({
            "type": "ScoreReceipt", "provider": self.name, "contract": self.contract_hash, "at": self.clock(), "step": key,
            "headSeq": head["seq"], "headHash": digest(head), "models": sorted(weights_hash(w) for w in models),
            "batchRoot": merkle_root([leaf_hash(v) for v in leaves]).hex()})
        self.store.put("leaves", key, leaves)
        self._leaves[key] = leaves
        scores, y = score(c["model"], models, data["x"][test]), data["y"][test]
        out = {"all": [auc(scores, y), len(test)]}
        for name in c["fairness"]["groups"]:
            feature = next(f for f in c["features"] if f["name"] == name)
            groups = [group_of(data["records"][i][name], feature) for i in test]
            for g in sorted({str(v) for v in groups if v is not None}):
                mine = np.array([str(v) == g for v in groups])
                if mine.sum() >= c["fairness"]["minPeople"]:  # small groups would expose people
                    out[f"{name}: {g}"] = [auc(scores[mine], y[mine]), int(mine.sum())]
        return {k: v for k, v in out.items() if v[0] is not None}, receipt

    def attack(self, models, head, bits):
        """A known attack on our own model: people it learned from may get better scores than others.

        For each part, compare people in it with people who are only in other parts. Returns
        {part: [how often the attack picks the right one of two, people in it, others]}.
        """
        self._check_head(head, bits)
        data, c, out = self._load(), self.contract, {}
        live = np.zeros(len(data["units"]), dtype=bool)
        live[self._allowed(range(len(live)), bits, "scoring")] = True
        trained = np.array([bool(self._uses.get(u)) for u in data["units"]], dtype=bool)
        for part, weights in models.items():
            p = np.clip(score(c["model"], [weights], data["x"]), 1e-9, 1 - 1e-9)
            fit = np.where(data["y"] == 1, np.log(p), np.log(1 - p))
            inside = trained & (data["shard"] == int(part))
            others = data["shard"] != int(part)
            known = live & ~np.isnan(data["y"]) & (inside | others)
            if min((known & inside).sum(), (known & others).sum()) >= c["fairness"]["minPeople"]:
                out[part] = [auc(fit[known], inside[known].astype(float)), int((known & inside).sum()), int((known & others).sum())]
        return out

    # --- For the independent auditor, who works on the provider's premises

    def open_steps(self, keys, head, bits):
        """Hand over what is needed to redo these steps. The records are already de-identified.

        `eligible` leaves out people who have withdrawn, even if their record is not yet sealed.
        They were rightly skipped by any batch that ran after they withdrew. People who set a
        use limit come with the steps they were in, so the auditor can see it was reached.
        """
        self._check_head(head, bits)
        data = self._load()
        eligible = {}
        for i in np.flatnonzero(~data["holdout"]):
            unit = data["units"][i]
            artefact = self._artefacts[unit]
            if (not is_revoked(bits, artefact["statusIndex"])
                    and refusal(artefact, self.contract, self.name, self.clock()) is None):
                limit = artefact["permission"].get("maxUses")
                eligible[unit] = {"since": artefact["createdAt"], "limit": limit,
                                  "uses": self._uses.get(unit, []) if limit is not None else []}
        rows = self.store.all("vault")
        units, steps = {}, {}
        for key in keys:
            leaves = self._leaves.get(key, [])
            steps[key] = leaves
            for leaf in leaves:
                i = data["index"].get(leaf["unit"])
                if i is not None and leaf["unit"] not in units:
                    row = rows[leaf["unit"]]
                    units[leaf["unit"]] = {"record": data["records"][i],
                                           "key": self._record_key(leaf["unit"], row).hex()}
        shared = {o["id"]: self.mask.shared(o["maskKey"]).hex()
                  for o in self.contract["providers"] if o["id"] != self.name}
        return {"steps": steps, "units": units, "noiseKey": self._noise.hex(), "pairs": shared,
                "eligible": eligible}

    def people_in(self, keys):
        """The batch lists of these steps, for the auditor's proof of removal."""
        return {k: self._leaves.get(k, []) for k in keys}

    # --- Revocation

    def erase_ended(self, head, bits):
        """Take every revoked or expired record out of use. Returns how many.

        Under rule 8(3) a sealed copy is kept for the contract's retention period. Only the
        retention officer's key opens it, and training code never sees it again.
        """
        self._check_head(head, bits)
        now, keep = self.clock(), self.contract["retention"]
        gone = [(u, row) for u, row in self.store.all("vault").items()
                if is_revoked(bits, self._artefacts[u]["statusIndex"])
                or now >= self._artefacts[u]["permission"]["expiresAt"]]
        with self.store.together():
            for unit, row in gone:
                if keep["days"]:
                    self.store.put("held", unit, {
                        "until": now + keep["days"] * 86400, "consentId": row["consentId"],
                        "sealed": seal(keep["officerKey"], canonical(self._open(unit, row)),
                                       [self.name, unit])})
                self.store.delete("vault", unit)  # the wrapped key goes with the ciphertext
        if gone:
            self._cache = None
        self.purge()
        return len(gone)

    def overdue(self, head, bits):
        """How many records are kept past their time: withdrawn or ended consents, and sealed copies."""
        self._check_head(head, bits)
        now = self.clock()
        ended = [u for u, a in self._artefacts.items() if now >= a["permission"]["expiresAt"] or is_revoked(bits, a["statusIndex"])]
        return (sum(self.store.get("vault", u) is not None for u in ended)
                + sum(now >= row["until"] for row in self.store.all("held").values()))

    def current_consent(self, unit):
        artefact = self._artefacts.get(unit)
        return artefact["consentId"] if artefact else None

    def purge(self):
        """Delete sealed copies whose retention period is over."""
        due = [u for u, row in self.store.all("held").items() if self.clock() >= row["until"]]
        for unit in due:
            self.store.delete("held", unit)
        return len(due)

    def custody(self, unit):
        """Where a person's record is now: in use, sealed until a date, or gone."""
        if self.store.get("vault", unit):
            return {"state": "in use"}
        held = self.store.get("held", unit)
        return {"state": "sealed", "until": held["until"]} if held else {"state": "erased"}

    def statement(self, unit, consent_id):
        """Our signed word on every step that used this person, and where the record is now."""
        return self.signer.sign({
            "type": "UseStatement", "contract": contract_hash(self.contract), "consentId": consent_id,
            "person": unit, "steps": sorted(self.batches_of(unit)), "custody": self.custody(unit),
            "at": self.clock()})

    def sealed_copy(self, unit):
        return self.store.get("held", unit)

    # --- A person's own rights

    def record_of(self, unit):
        row = self.store.get("vault", unit)
        return self._open(unit, row) if row else None

    def correct(self, unit, changes):
        """Replace wrong values (section 12). Later batches use the corrected record."""
        record = self.record_of(unit)
        if record is None:
            raise ProviderError("this record is no longer in use")
        allowed = {f["name"]: f for f in [*self.contract["features"], self.contract["label"]]}
        for name, value in changes.items():
            f = allowed.get(name)
            if f is None or not valid_value(value, f):
                raise ProviderError(f"{name} cannot take that value")
        consent_id = self._artefacts[unit]["consentId"]
        self.store.put("vault", unit, self._seal(unit, consent_id, {**record, **changes}))
        self._cache = None

    def tainted(self, keys, bits):
        """Which of these steps used someone who has since revoked, or has ended this use."""
        def ended(step, unit):
            artefact = self._artefacts[unit]
            return is_revoked(bits, artefact["statusIndex"]) or (
                step.startswith("synthetic/") and "synthetic" not in artefact["permission"]["uses"])
        return [k for k in keys if any(ended(k, leaf["unit"]) for leaf in self._leaves.get(k, []))]

    def lapsed(self, keys):
        """Which of these steps used someone whose consent has run out and was not renewed."""
        now = self.clock()
        return [k for k in keys if any(now >= self._artefacts[leaf["unit"]]["permission"]["expiresAt"]
                                       for leaf in self._leaves.get(k, []))]

    def ping(self):
        return self.name

    def intake(self):
        return self.store.get("meta", "intake")

    def summary(self, bits):
        gone = sum(is_revoked(bits, a["statusIndex"]) for a in self._artefacts.values())
        return {"intake": self.intake(), "admitted": len(self._artefacts), "withdrawn": gone,
                "inUse": len(self.store.all("vault")), "sealed": len(self.store.all("held")),
                "participations": self.participations()}

    def step_sizes(self, keys):
        return {k: len(self._leaves.get(k, [])) for k in keys}

    def evidence(self, keys):
        """Batch lists for the audit file. Each distinct leaf is listed once."""
        table, batches, index = {}, {}, {}
        for key in keys:
            batches[key] = []
            for leaf in self._leaves.get(key, []):
                name = index.setdefault((leaf["unit"], leaf["record"]), str(len(index)))
                table[name] = leaf
                batches[key].append(name)
        return {"leaves": table, "batches": batches}

    def participations(self):
        """The most training batches any one person has been in, for the auditor's epsilon."""
        return max(map(len, self._uses.values()), default=0)

    def leaves(self, key):
        return self._leaves.get(key, [])

    def proof(self, key, unit):
        leaves = self.leaves(key)
        for i, leaf in enumerate(leaves):
            if leaf["unit"] == unit:
                return leaf, merkle_proof([leaf_hash(v) for v in leaves], i)
        return None

    def batches_of(self, unit):
        return [k for k, leaves in self._leaves.items() if any(v["unit"] == unit for v in leaves)]

    def consent_ids(self, held_only=False):
        held = self.store.all("vault") if held_only else None
        return [a["consentId"] for u, a in self._artefacts.items() if held is None or u in held]


def pair_pad(shared, contract, context, participants, n):
    return uniform64(prf(shared, contract, *context, participants), n)


def table_size(contract):
    bins = contract["synthetic"]["bins"]
    return 2 + sum(2 * len(f.get("values", range(bins))) for f in contract["features"])


def synthetic_sigma(contract):
    return contract["synthetic"]["noiseMultiplier"] * math.sqrt(len(contract["features"]) + 1)


def valid_value(value, feature):
    if "values" in feature:
        return value in feature["values"]
    if "min" not in feature:
        return value in (0, 1)
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= min(0, feature["min"]))


def group_of(value, feature):
    """The value itself, or the lower or upper half of a number's range."""
    if value is None or "values" in feature:
        return value
    middle = (feature["min"] + feature["max"]) / 2
    return f"under {middle:g}" if value < middle else f"{middle:g} and over"


def score(model, models, x):
    """The served model is the mean probability of the shard models."""
    return np.mean([predict(model, w, x) for w in models], axis=0)


def auc(scores, y):
    if not 0 < y.sum() < len(y):
        return None
    _, place, equal = np.unique(scores, return_inverse=True, return_counts=True)
    ranks = (np.cumsum(equal) - (equal - 1) / 2)[place]  # ties share the average of their ranks
    pos = y == 1
    n1, n0 = pos.sum(), (~pos).sum()
    return float((ranks[pos].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))
