"""A training data provider: a hospital or bank that never lets raw records out."""

import json
import math
import re
import secrets
import time

import numpy as np
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .consent import check_head, is_revoked, refusal
from .contract import check_contract, contract_hash, dimension
from .crypto import (
    MaskKey,
    Signer,
    b64,
    canonical,
    digest,
    gaussian,
    leaf_hash,
    merkle_proof,
    merkle_root,
    prf,
    sha,
    unb64,
    uniform64,
    verify,
    weights_hash,
)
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
        self._last_seq = store.get("meta", "lastSeq", -1)
        self._cache = None

    def identity(self):
        return {"id": self.name, "key": self.signer.public, "maskKey": self.mask.public}

    def accept(self, contract):
        check_contract(contract)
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
        self._check_head(head, bits)
        report = {"received": len(rows), "admitted": 0, "refused": {}, "masked": {}}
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
        self.store.put_many("vault", vault)
        self.store.put_many("artefact", artefacts)
        self._artefacts.update(artefacts)
        self._cache = None
        report["admitted"] = len(vault)
        self.store.put("meta", "intake", report)
        return report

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
        note, masked = redact(row.get("note", ""), row["identity"])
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
        return record, masked, None

    def _seal(self, unit, consent_id, record):
        key, nonce, wrap_nonce = (secrets.token_bytes(n) for n in (32, 12, 12))
        aad = canonical([self.name, unit, consent_id])
        return {
            "consentId": consent_id,
            "data": b64(nonce + AESGCM(key).encrypt(nonce, canonical(record), aad)),
            "key": b64(wrap_nonce + self._wrap.encrypt(wrap_nonce, key, aad)),
            "commitment": prf(key, "record", record).hex(),
        }

    def _open(self, unit, row):
        aad = canonical([self.name, unit, row["consentId"]])
        wrapped, data = unb64(row["key"]), unb64(row["data"])
        key = self._wrap.decrypt(wrapped[:12], wrapped[12:], aad)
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
            shards = np.array([shard_of(c["id"], u, c["training"]["shards"]) for u in units])
            holdout = np.array([int(digest(["holdout", c["id"], u])[:8], 16) / 2**32 < HOLDOUT_SHARE
                                for u in units])
            self._cache = {
                "units": units, "records": records, "leaves": leaves,
                "x": np.array(rows, dtype=np.float64).reshape(-1, dimension(c)),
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
            artefact = self._artefacts[data["units"][i]]
            if (not is_revoked(bits, artefact["statusIndex"])
                    and refusal(artefact, self.contract, self.name, now, use) is None):
                keep.append(int(i))
        return keep

    def contribute(self, shard, round_no, gen, weights, head, bits):
        """One differentially private, masked update and the signed receipt for its batch."""
        self._check_head(head, bits)
        key = f"{shard}/{round_no}/{gen}"
        if key in self._leaves:
            raise ProviderError("this step already ran; its noise must not be used twice")
        data = self._load()
        members = np.flatnonzero((data["shard"] == shard) & ~data["holdout"])
        draw = uniform64(prf(self._noise, "sample", self.contract["id"], shard, round_no, gen),
                         len(data["units"]))[members]
        threshold = int(self.contract["privacy"]["sampleRate"] * 2.0**64)
        batch = self._allowed(members[draw < np.uint64(threshold)], bits, "federated")
        masked = self._update(batch, shard, round_no, gen, weights)
        return self._receipt("BatchReceipt", key, [data["leaves"][i] for i in batch], masked, head,
                             {"shard": shard, "round": round_no, "gen": gen,
                              "weightsIn": weights_hash(weights)}), masked

    def _update(self, batch, shard, round_no, gen, weights):
        data, p = self._load(), self.contract["privacy"]
        x, y = data["x"][batch], data["y"][batch]
        w = np.asarray(weights, dtype=np.float64)
        error = 1 / (1 + np.exp(-(x @ w))) - y
        grads = error[:, None] * x
        norms = np.linalg.norm(grads, axis=1)
        grads *= np.minimum(1.0, p["clip"] / np.maximum(norms, 1e-12))[:, None]
        noise = gaussian(prf(self._noise, "noise", self.contract["id"], shard, round_no, gen),
                         len(w), p["noiseMultiplier"] * p["clip"])
        return self._mask(grads.sum(axis=0) + noise, ["round", shard, round_no, gen])

    def _mask(self, values, context):
        """Fixed point plus pairwise masks that cancel only when every provider is summed."""
        total = np.rint(values * self.contract["training"]["fixedPoint"]).astype(np.int64)
        total = total.astype(np.uint64)
        for other in self.contract["providers"]:
            if other["id"] == self.name:
                continue
            seed = prf(self.mask.shared(other["maskKey"]), self.contract_hash, *context)
            pad = uniform64(seed, len(values))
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
        return receipt

    def recompute(self, receipt, weights):
        """Redo a past step from the sealed records and compare it with its receipt.

        Runs inside the provider. Returns None if any of the records has been erased.
        """
        shard, round_no, gen = receipt["shard"], receipt["round"], receipt["gen"]
        data = self._load()
        leaves = self._leaves[f"{shard}/{round_no}/{gen}"]
        batch = [data["index"].get(leaf["unit"]) for leaf in leaves]
        if None in batch:
            return None
        same_records = [data["leaves"][i] for i in batch] == leaves
        return same_records and sha(
            self._update(batch, shard, round_no, gen, weights)) == receipt["update"]

    def synthesise(self, run, head, bits):
        """Noisy label-by-feature counts, from which synthetic rows are drawn.

        Each person adds one to one cell per table, so the L2 sensitivity is sqrt(tables).
        """
        self._check_head(head, bits)
        key = f"synthetic/{run}"
        if key in self._leaves:
            raise ProviderError("this release already ran; its noise must not be used twice")
        data, c = self._load(), self.contract
        bins = c["synthetic"]["bins"]
        batch = self._allowed(np.flatnonzero(~data["holdout"]), bits, "synthetic")
        counts = []
        for f in c["features"]:
            table = np.zeros((2, len(f.get("values", range(bins)))))
            for i in batch:
                b = bin_of(data["records"][i][f["name"]], f, bins)
                if b is not None:
                    table[int(data["y"][i]), b] += 1
            counts.append(table.ravel())
        labels = np.bincount(data["y"][batch].astype(int), minlength=2).astype(float)
        flat = np.concatenate([labels, *counts])
        sd = c["synthetic"]["noiseMultiplier"] * math.sqrt(len(counts) + 1)
        flat += gaussian(prf(self._noise, "synthetic", c["id"], run), len(flat), sd)
        masked = self._mask(flat, ["synthetic", run])
        return self._receipt("SyntheticReceipt", key, [data["leaves"][i] for i in batch], masked,
                             head, {"run": run}), masked

    def evaluate(self, models):
        """AUC of the averaged model on held-out people. Only the score leaves."""
        data = self._load()
        test = data["holdout"]
        y = data["y"][test]
        if not 0 < y.sum() < len(y):
            return None
        return auc(score(models, data["x"][test]), y), int(test.sum())

    # --- Revocation

    def erase_ended(self, head, bits):
        """Erase the records behind every revoked or expired consent. Returns how many."""
        self._check_head(head, bits)
        now = self.clock()
        gone = [u for u, row in self.store.all("vault").items()
                if is_revoked(bits, self._artefacts[u]["statusIndex"])
                or now >= self._artefacts[u]["permission"]["expiresAt"]]
        for unit in gone:
            self.store.delete("vault", unit)  # the wrapped key goes with the ciphertext
        if gone:
            self._cache = None
        return len(gone)

    def tainted(self, keys, bits):
        """Which of these steps used someone who has since revoked."""
        return [k for k in keys if any(
            is_revoked(bits, self._artefacts[leaf["unit"]]["statusIndex"])
            for leaf in self._leaves.get(k, []))]

    def participations(self):
        """The most training batches any one person has been in, for the auditor's epsilon."""
        counts = {}
        for key, leaves in self._leaves.items():
            if not key.startswith("synthetic/"):
                for leaf in leaves:
                    counts[leaf["unit"]] = counts.get(leaf["unit"], 0) + 1
        return max(counts.values(), default=0)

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

    def artefacts(self):
        return dict(self._artefacts)

    def holds(self, unit):
        return self.store.get("vault", unit) is not None


def score(models, x):
    """The served model is the mean probability of the shard models."""
    return np.mean([1 / (1 + np.exp(-(x @ np.asarray(w)))) for w in models], axis=0)


def auc(scores, y):
    order = np.argsort(scores, kind="stable")
    ranks = np.empty(len(scores))
    ranks[order] = np.arange(1, len(scores) + 1)
    for value in np.unique(scores):  # average the ranks of ties
        tied = scores == value
        if tied.sum() > 1:
            ranks[tied] = ranks[tied].mean()
    pos = y == 1
    n1, n0 = pos.sum(), (~pos).sum()
    return float((ranks[pos].sum() - n1 * (n1 + 1) / 2) / (n1 * n0))
