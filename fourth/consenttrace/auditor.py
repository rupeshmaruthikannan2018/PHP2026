"""The independent data auditor: redoes every step before a model may be released.

A receipt shows which consents a provider listed. It cannot show that the update really came
from those records. The auditor closes that gap. It works at each provider, opens the
de-identified records, redoes the arithmetic with its own code, and signs what it found.
Sections 8(2) and 10(2)(b) of the DPDP Act are the basis for such a role.
"""

import math

import numpy as np

from .bundle import step_key
from .consent import is_revoked
from .contract import contract_hash
from .crypto import (
    Signer,
    digest,
    discrete_gaussian,
    leaf_hash,
    lot,
    merkle_root,
    prf,
    sha,
    unb64,
    verify,
    weights_hash,
)
from .models import initial
from .provider import bin_of, featurise, pair_pad, shard_of, synthetic_sigma, table_size


class Auditor:
    def __init__(self, name, store, clock):
        self.name = name
        self.store = store
        self.clock = clock
        key = store.get("meta", "key")
        if key is None:
            key = Signer().private_bytes.hex()
            store.put("meta", "key", key)
        self.signer = Signer(bytes.fromhex(key))
        self.reach = None  # reach(provider name, its key in the contract) connects to it

    @property
    def public(self):
        return self.signer.public

    def ping(self):
        return True

    def sign_terms(self, terms):
        if terms["auditor"] != {"id": self.name, "key": self.public}:
            raise ValueError("these terms do not name this auditor")
        if self.store.get("meta", "contract"):
            raise ValueError("this auditor already has a contract")
        self.store.put("meta", "contract", digest(terms))
        return self.signer.sign_detached(terms)

    def reports(self):
        return list(self.store.all("report").values())

    def done(self):
        """{provider: {step: update hash}} for every step already found correct."""
        out = {}
        for r in self.reports():
            out.setdefault(r["provider"], {}).update(r["correct"])
        return out

    def inspect(self, contract, entries, payloads, weights, head, bits):
        """Check the steps in `entries` that have not been checked. Returns the problems.

        `payloads` maps an entry index to its masked updates, `weights` to its input weights.
        `head` and `bits` are the current withdrawal list, which each provider checks itself.
        """
        if contract_hash(contract) != self.store.get("meta", "contract"):
            raise ValueError("this is not the contract the auditor signed")
        keys = {p["id"]: p["key"] for p in contract["providers"]}
        done, todo = self.done(), {}
        for e in entries:
            for r in e["receipts"]:
                if done.get(r["provider"], {}).get(step_key(e)) != r["update"]:
                    todo.setdefault(r["provider"], []).append((e, r))
        opened = {n: self.reach(n, keys[n]).open_steps([step_key(e) for e, _ in work], head, bits)
                  for n, work in todo.items()}
        problems = []
        for name, work in todo.items():
            found = self._keys_hold(contract, name, opened)
            correct, records = {}, self._records(contract, opened[name])
            for e, receipt in work:
                wrong = found or self._check(
                    contract, name, e, receipt, payloads[str(e["index"])][name],
                    weights.get(str(e["index"])), opened[name], records)
                if wrong:
                    problems.append(f"{name}, step {step_key(e)}: {wrong}")
                else:
                    correct[step_key(e)] = receipt["update"]
            report = self.signer.sign({
                "type": "InspectionReport", "auditor": self.name, "provider": name,
                "contract": contract_hash(contract), "at": self.clock(),
                "correct": correct, "problems": len(work) - len(correct)})
            self.store.put("report", digest(report), report)
        return problems

    def certificate(self, consent_id):
        return self.store.get("certificate", consent_id)

    def certify_removal(self, contract, consent, release, entries, head, bits):
        """Sign that a withdrawn person is in no step behind the released model.

        `entries` must be the whole chain of steps from the starting weights to each released
        part, plus the synthetic set if one is in use. The auditor follows the chain itself and
        reads the batch lists at the provider, so the trainer cannot leave a step out.
        """
        if contract_hash(contract) != self.store.get("meta", "contract"):
            raise ValueError("this is not the contract the auditor signed")
        manager, consumer = contract["consentManager"]["key"], contract["consumer"]["key"]
        name = consent["dataProvider"]
        key = next(p["key"] for p in contract["providers"] if p["id"] == name)
        if not (verify(manager, consent) and verify(manager, head) and sha(bits) == head["listHash"]
                and verify(consumer, release) and all(verify(consumer, e) for e in entries)):
            raise ValueError("a signature does not hold")
        if not is_revoked(bits, consent["statusIndex"]):
            raise ValueError("this consent has not been withdrawn")
        self._follow(contract, release, entries)
        if any(v["unit"] == consent["principal"]["ref"] for v in self._people(name, key, entries)):
            raise ValueError("this person is still in the model")
        certificate = self.signer.sign({
            "type": "RemovalCertificate", "auditor": self.name, "contract": contract_hash(contract),
            "consentId": consent["consentId"], "person": consent["principal"]["ref"],
            "at": self.clock(), "listSeq": head["seq"], "release": release["index"],
            "models": release["models"], "stepsChecked": len(entries),
            "synthetic": any(e["type"] == "Synthetic" for e in entries)})
        self.store.put("certificate", consent["consentId"], certificate)
        return certificate

    @staticmethod
    def _follow(contract, release, entries):
        """The steps must lead from the starting weights to every released part, with none left out."""
        for shard, final in release["models"].items():
            chain = sorted((e for e in entries if e["type"] == "Round" and str(e["shard"]) == shard),
                           key=lambda e: e["round"])
            at = weights_hash(initial(contract))
            for e in chain:
                if e["weightsIn"] != at:
                    raise ValueError("a step is missing")
                at = e["weightsOut"]
            if at != final or len(chain) != contract["training"]["rounds"]:
                raise ValueError("these steps do not lead to the released model")

    def _people(self, name, key, entries):
        """Everyone in these steps at one provider, from lists that match the signed receipts."""
        mine = [(e, r) for e in entries for r in e["receipts"] if r["provider"] == name]
        lists = self.reach(name, key).people_in([step_key(e) for e, _ in mine])
        for e, r in mine:
            leaves = lists[step_key(e)]
            if not verify(key, r) or merkle_root([leaf_hash(v) for v in leaves]).hex() != r["batchRoot"]:
                raise ValueError(f"the list of people in step {step_key(e)} was changed")
            yield from leaves

    def certify_release(self, contract, release, entries, withdrawn, head, bits, approval, days):
        """A passport for the released model: what was checked, when, and until when to rely on it.

        `withdrawn` is the consent manager's signed list of everyone who left, with every earlier
        version of their consent. The people behind each step are read at the providers.
        """
        if contract_hash(contract) != self.store.get("meta", "contract"):
            raise ValueError("this is not the contract the auditor signed")
        manager, consumer, now = contract["consentManager"]["key"], contract["consumer"]["key"], self.clock()
        if not (verify(manager, withdrawn) and withdrawn["type"] == "WithdrawalRecord" and verify(manager, head)
                and sha(bits) == head["listHash"] and verify(consumer, release) and all(verify(consumer, e) for e in entries)):
            raise ValueError("a signature does not hold")
        if max(now - withdrawn["at"], now - head["issuedAt"]) > contract["consent"]["maxListAgeSeconds"]:
            raise ValueError("the withdrawal list is too old")
        if contract.get("release", {}).get("approval") and not (
                approval and verify(consumer, approval) and approval["type"] == "Approval" and approval["releaseHash"] == digest(release)):
            raise ValueError("this release was not approved")
        self._follow(contract, release, entries)
        done, gone, people = self.done(), set(withdrawn["consents"]), 0
        for e in entries:
            for r in e["receipts"]:
                if done.get(r["provider"], {}).get(step_key(e)) != r["update"]:
                    raise ValueError(f"step {step_key(e)} was not redone yet")
        for p in contract["providers"]:
            here = {}
            for leaf in self._people(p["id"], p["key"], entries):
                here[leaf["unit"]] = leaf["consentId"]
            if gone & set(here.values()):
                raise ValueError("someone who left is still in the model")
            people += len(here)
        return self.signer.sign({
            "type": "ReleasePassport", "auditor": self.name, "contract": contract_hash(contract), "at": now,
            "until": now + days * 86400, "release": release["index"], "releaseHash": digest(release),
            "releasedAt": release["at"], "models": release["models"], "epsilon": release["epsilon"],
            "delta": contract["privacy"]["delta"], "stepsRedone": len(entries), "peopleAtLeast": people // 50 * 50,
            "headSeq": head["seq"], "listHash": head["listHash"], "approved": bool(approval)})

    @staticmethod
    def _keys_hold(contract, name, opened):
        """The provider's secrets must be the ones it was committed to before training."""
        mine = opened[name]
        commitment = next(p["noiseCommitment"] for p in contract["providers"] if p["id"] == name)
        if prf(bytes.fromhex(mine["noiseKey"]), "commitment").hex() != commitment:
            return "the noise key is not the one in the contract"
        for other, theirs in opened.items():
            if other != name and theirs["pairs"][name] != mine["pairs"][other]:
                return f"the mask shared with {other} does not match"
        return None

    @staticmethod
    def _records(contract, opened):
        """Encode each record once, and tie it to the commitment in the batch lists."""
        out = {}
        for unit, item in opened["units"].items():
            record = item["record"]
            out[unit] = {
                "commitment": prf(bytes.fromhex(item["key"]), "record", record).hex(),
                "x": featurise(record, contract), "y": record[contract["label"]["name"]],
                "record": record}
        return out

    def _check(self, contract, name, entry, receipt, payload, weights, opened, records):
        key, leaves = step_key(entry), opened["steps"][step_key(entry)]
        raw = unb64(payload)
        if sha(raw) != receipt["update"]:
            return "the stored update is not the one signed"
        rows = [records.get(leaf["unit"]) for leaf in leaves]
        if any(r is None for r in rows):
            return "a record is no longer there to check"
        if any(r["commitment"] != leaf["record"] for r, leaf in zip(rows, leaves)):
            return "a record was changed after it was used"
        whole = np.frombuffer(raw, dtype="<u8").copy()
        context = (["synthetic", entry["run"]] if entry["type"] == "Synthetic"
                   else ["round", entry["shard"], entry["round"], entry["gen"]])
        for other in receipt["participants"]:
            if other != name:
                pad = pair_pad(bytes.fromhex(opened["pairs"][other]), contract_hash(contract),
                               context, receipt["participants"], len(whole))
                whole = whole - pad if name < other else whole + pad
        noise_key = bytes.fromhex(opened["noiseKey"])
        if entry["type"] == "Synthetic":
            noise = discrete_gaussian(prf(noise_key, "synthetic", contract["id"], entry["run"]),
                                      table_size(contract), synthetic_sigma(contract))
            expected, slack = self._tables(contract, rows), 0
        else:
            wrong = self._sampling(contract, entry, receipt, noise_key, leaves, opened["eligible"])
            if wrong:
                return wrong
            p = contract["privacy"]
            sigma = p["noiseMultiplier"] * p["clip"] * contract["training"]["fixedPoint"]
            noise = discrete_gaussian(prf(noise_key, "noise", contract["id"], *context[1:]),
                                      len(whole), sigma)
            # Two correct programs may round a borderline value apart, by one unit each.
            expected, slack = self._gradient_sum(contract, weights, rows), 3
        difference = np.abs(whole.astype(np.int64) - noise - expected)
        if difference.max(initial=0) > slack:
            return f"step {key} was not computed from the listed records"
        return None

    @staticmethod
    def _sampling(contract, entry, receipt, noise_key, leaves, eligible):
        seed = prf(noise_key, "sample", contract["id"], entry["shard"], entry["round"], entry["gen"])
        limit = int(contract["privacy"]["sampleRate"] * 2.0**64)
        listed = {leaf["unit"] for leaf in leaves}
        if any(lot(seed, u) >= limit for u in listed):
            return "someone was added who was not drawn"
        shards = contract["training"]["shards"]
        for u, person in eligible.items():
            if (u in listed or lot(seed, u) >= limit or person["since"] > receipt["at"]
                    or shard_of(contract["id"], u, shards) != entry["shard"]):
                continue
            if person["limit"] is None or len(person["uses"]) < person["limit"]:
                return "someone who was drawn was left out"
        return None

    @staticmethod
    def _gradient_sum(contract, weights, rows):
        """Person by person from the definition, on purpose not the provider's code."""
        clip, scale = contract["privacy"]["clip"], contract["training"]["fixedPoint"]
        w, total = np.array(weights), np.zeros(len(weights), dtype=np.int64)
        hidden = contract["model"].get("hidden")
        for row in rows:
            x = np.array(row["x"])
            if hidden is None:
                g = (_sigmoid(float(np.dot(w, x))) - row["y"]) * x
            else:
                split = len(x) * hidden
                first, out, bias = w[:split].reshape(len(x), hidden), w[split:-1], w[-1]
                z = np.tanh(np.dot(x, first))
                error = _sigmoid(float(np.dot(z, out) + bias)) - row["y"]
                g = np.concatenate([np.outer(x, error * out * (1 - z**2)).ravel(), error * z, [error]])
            length = math.sqrt(float(np.dot(g, g)))
            if length > clip:
                g = g * (clip / length)
            total += np.trunc(g * scale).astype(np.int64)
        return total

    @staticmethod
    def _tables(contract, rows):
        bins, out = contract["synthetic"]["bins"], [0, 0]
        for row in rows:
            out[row["y"]] += 1
        for f in contract["features"]:
            width = len(f.get("values", range(bins)))
            cells = [0] * (2 * width)
            for row in rows:
                b = bin_of(row["record"][f["name"]], f, bins)
                if b is not None:
                    cells[row["y"] * width + b] += 1
            out += cells
        return np.array(out, dtype=np.int64)


def _sigmoid(v):
    return 1 / (1 + math.exp(-v)) if v > -500 else 0.0
