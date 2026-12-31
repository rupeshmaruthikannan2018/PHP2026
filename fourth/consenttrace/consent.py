"""Consent artefacts, and the consent manager that signs, tracks and revokes them.

The artefact follows the field groups of MeitY's Electronic Consent Framework and the
ABDM consent artefact: parties, purpose, data, permission, validity and signature. Those
specifications define no purpose for model training, so `AITRAIN` below is our extension.
"""

import secrets
import threading

from .crypto import Signer, b64, digest, sha, verify

TRAINING_PURPOSE = "AITRAIN"
MIN_LIST_BITS = 131072  # the W3C Bitstring Status List minimum, so one index hides in a crowd


class ConsentError(Exception):
    pass


def build_artefact(*, provider, consumer, manager, principal, purpose, fields, created_at,
                   expires_at, notice, status_index, adult=True, guardian=None,
                   uses=("federated", "synthetic"), max_uses=None, replaces=None,
                   source="form"):
    return {
        "type": "ConsentArtefact",
        "version": "1.0",
        "consentId": secrets.token_hex(16),
        "replaces": replaces,
        "source": source,  # given on our form, or imported from an earlier record
        "createdAt": created_at,
        "consentManager": manager,
        "dataProvider": provider,
        "dataConsumer": consumer,
        "principal": {"ref": principal, "adult": adult, "guardian": guardian},
        "purpose": purpose,
        "fields": sorted(fields),
        "permission": {
            "accessMode": "TRAIN_IN_PLACE",
            "uses": sorted(uses),
            "validFrom": created_at,
            "expiresAt": expires_at,
            "maxUses": max_uses,  # the most training steps this person allows, or None
        },
        "notice": notice,
        "statusIndex": status_index,
    }


def refusal(artefact, contract, provider, now, use="federated"):
    """Why this consent does not permit this use right now, or None if it does.

    Signature and revocation are separate checks: see `verify` and `is_revoked`.
    """
    if artefact["purpose"] != contract["purpose"]["code"]:
        return "purpose"
    if artefact["dataProvider"] != provider or artefact["dataConsumer"] != contract["consumer"]["id"]:
        return "parties"
    if not set(contract["consentFields"]) <= set(artefact["fields"]):
        return "fields"
    if use not in artefact["permission"]["uses"]:
        return "use"
    if not artefact["principal"]["adult"]:
        if not contract["children"]["allowed"]:
            return "child"
        if not guardian_verified(artefact["principal"]["guardian"]):
            return "guardian"
    if not artefact["permission"]["validFrom"] <= now < artefact["permission"]["expiresAt"]:
        return "expired"
    return None


# The ways rule 10 of the DPDP Rules 2025 allows a parent's identity and age to be checked.
GUARDIAN_CHECKS = ("details already held", "details provided", "authorised token", "digital locker")


def guardian_verified(guardian):
    return bool(guardian and guardian.get("ref") and guardian.get("adult") is True
                and guardian.get("verifiedBy") in GUARDIAN_CHECKS)


def is_revoked(bits, index):
    return bool(bits[index // 8] >> (7 - index % 8) & 1)


class ConsentManager:
    """Signs consent artefacts and publishes one signed revocation list for everybody.

    The trainer must register every log entry here before it counts. That fixes the order
    of batches and withdrawals: an entry is refused if the list it relies on has been
    replaced, and each new list signs the log as it stood.
    """

    def __init__(self, name, store, clock, capacity=MIN_LIST_BITS):
        self.name = name
        self.store = store
        self.clock = clock
        saved = store.get("meta", "state")
        if saved is None:
            saved = {"key": Signer().private_bytes.hex(), "bits": max(MIN_LIST_BITS, capacity)}
            saved["bits"] += -saved["bits"] % 8
            store.put("meta", "state", saved)
            store.put("list", "current", bytes(saved["bits"] // 8).hex())
        self.signer = Signer(bytes.fromhex(saved["key"]))
        self.capacity = saved["bits"]
        self._bits = bytearray.fromhex(store.get("list", "current"))
        self._artefacts = store.all("artefact")
        self._used = {a["statusIndex"] for a in self._artefacts.values()}
        self._versions = {}
        for a in sorted(self._artefacts.values(), key=lambda a: a["createdAt"]):
            self._versions.setdefault(a["principal"]["ref"], []).append(a["consentId"])
        self._heads = sorted(store.all("head").values(), key=lambda h: h["seq"])
        self._anchor = store.get("meta", "anchor")
        self._lock = threading.RLock()
        self._repair()

    def _repair(self):
        """Earlier versions could stop halfway through a withdrawal. Finish it."""
        with self.store.together():
            for consent_id, a in self._artefacts.items():
                if is_revoked(self._bits, a["statusIndex"]) and self.revoked_at(consent_id) is None:
                    self.store.put("revocation", consent_id, {"consentId": consent_id, "at": self.clock()})
            if self._heads and self._heads[-1]["listHash"] != sha(bytes(self._bits)):
                self._publish()

    @property
    def public(self):
        return self.signer.public

    def record(self, length, entry_hash, seq=None):
        """Register one log entry. False means a newer withdrawal list came first."""
        with self._lock:
            last = self._anchor
            if last and last == {"length": length, "hash": entry_hash}:
                return True  # a repeat after a lost reply
            if length != (last["length"] if last else 0) + 1:
                raise ConsentError("the training log does not continue from the last entry")
            if seq is not None and seq != self._heads[-1]["seq"]:
                return False
            self._anchor = {"length": length, "hash": entry_hash}
            self.store.put("meta", "anchor", self._anchor)
            return True

    def _free_index(self):
        if len(self._used) >= self.capacity:
            raise ConsentError("status list is full")
        while True:
            index = secrets.randbelow(self.capacity)
            if index not in self._used:
                self._used.add(index)
                return index

    def ping(self):
        return self.name

    def add_notice(self, notice):
        """Keep the exact notice shown, under its hash."""
        key = digest(notice)
        self.store.put("notice", key, notice)
        return {"id": notice["id"], "language": notice["language"], "hash": key}

    def notices(self):
        return self.store.all("notice")

    def refuse(self, provider, notice):
        """Record that someone said no. Consent managers must keep refusals too."""
        self.store.put("refusal", secrets.token_hex(16),
                       {"at": self.clock(), "provider": provider, "notice": notice})

    def counts(self):
        return {"given": len(self._artefacts), "refused": len(self.store.all("refusal")),
                "withdrawn": len(self.revocations())}

    def issue_many(self, requests):
        """Sign a batch of consents. Each request is build_artefact's per-person arguments."""
        out, shown = [], self.notices()
        for request in requests:
            if request.get("notice", {}).get("hash") not in shown:
                raise ConsentError("a consent needs the notice that was shown")
            limit, old = request.get("max_uses"), request.get("replaces")
            if limit is not None and (type(limit) is not int or limit < 1):
                raise ConsentError("a use limit must be a whole number from 1")
            if old is not None:
                versions = self.history(old)
                if not versions or versions[-1]["consentId"] != old or self.revoked_at(old):
                    raise ConsentError("only a live, current consent can be replaced")
                if request["principal"] != versions[-1]["principal"]["ref"]:
                    raise ConsentError("a new version must be for the same person")
            artefact = build_artefact(
                manager=self.name, status_index=self._free_index(), **request)
            out.append(self.signer.sign(artefact))
        self.store.put_many("artefact", [(a["consentId"], a) for a in out])
        self._artefacts.update((a["consentId"], a) for a in out)
        for a in out:
            self._versions.setdefault(a["principal"]["ref"], []).append(a["consentId"])
        return out

    def history(self, consent_id):
        """Every version of one person's consent, oldest first."""
        artefact = self._artefacts.get(consent_id)
        if artefact is None:
            return []
        return [self._artefacts[c] for c in self._versions[artefact["principal"]["ref"]]]

    def ended(self, since):
        """Consents that ran out after `since` and were not renewed or withdrawn."""
        now = self.clock()
        return [c["consentId"] for c in (self._artefacts[v[-1]] for v in self._versions.values())
                if since < c["permission"]["expiresAt"] <= now
                and not is_revoked(self._bits, c["statusIndex"])]

    def ending(self, before):
        """Live consents that end before a given time, soonest first."""
        now, found = self.clock(), []
        for versions in self._versions.values():
            c = self._artefacts[versions[-1]]
            if (now < c["permission"]["expiresAt"] < before
                    and not is_revoked(self._bits, c["statusIndex"])):
                found.append((c["permission"]["expiresAt"], c["consentId"]))
        return [consent_id for _, consent_id in sorted(found)]

    def revoke(self, consent_ids):
        """Withdraw consents and publish a new head at once. Withdrawal is never undone.

        It covers every version of a person's consent, so older training is reached too.
        """
        with self._lock:
            return self._revoke(consent_ids)

    def _revoke(self, consent_ids):
        unknown = [c for c in consent_ids if c not in self._artefacts]
        if unknown:
            raise ConsentError(f"unknown consent {unknown[0]}")
        events = []
        for consent_id in [a["consentId"] for c in consent_ids for a in self.history(c)]:
            index = self._artefacts[consent_id]["statusIndex"]
            if not is_revoked(self._bits, index):
                self._bits[index // 8] |= 1 << (7 - index % 8)
                events.append((consent_id, {"consentId": consent_id, "at": self.clock()}))
        with self.store.together():
            self.store.put("list", "current", self._bits.hex())
            self.store.put_many("revocation", events)
            return self._publish()

    def publish(self):
        with self._lock:
            return self._publish()

    def _publish(self):
        bits = bytes(self._bits)
        previous = self._heads[-1] if self._heads else None
        head = self.signer.sign({
            "type": "StatusHead",
            "seq": previous["seq"] + 1 if previous else 0,
            "prev": digest(previous) if previous else None,
            "issuedAt": self.clock(),
            "listHash": sha(bits),
            "listBits": self.capacity,
            "logAnchor": self._anchor,
        })
        with self.store.together():
            if not previous or previous["listHash"] != head["listHash"]:
                self.store.put("snapshot", head["listHash"], b64(bits))
            self.store.put("head", head["seq"], head)
        self._heads.append(head)
        return head

    def latest(self):
        """The newest head with its list. Everyone gets the same answer, so asking
        does not tell the consent manager whose data is being trained on."""
        with self._lock:
            return self._heads[-1], bytes(self._bits)

    def heads(self):
        return list(self._heads)

    def snapshots(self):
        return self.store.all("snapshot")

    def artefact(self, consent_id):
        return self._artefacts.get(consent_id)

    def artefacts(self, consent_ids):
        return {c: self._artefacts[c] for c in consent_ids if c in self._artefacts}

    def versions(self, consent_ids):
        """These consents with every earlier and later version of each."""
        return {a["consentId"]: a for c in consent_ids for a in self.history(c)}

    def withdrawn_ids(self):
        return list(self.revocations())

    def revoked_at(self, consent_id):
        return (self.store.get("revocation", consent_id) or {}).get("at")

    def statement(self, consent_id):
        """Our signed word on whether, and when, this consent was withdrawn."""
        return self.signer.sign({"type": "ConsentStatement", "consentId": consent_id,
                                 "revokedAt": self.revoked_at(consent_id), "at": self.clock()})

    def withdrawal_record(self):
        """Everyone who has withdrawn, signed. Kept outside the project, so an old backup can catch up."""
        with self._lock:
            return self.signer.sign({"type": "WithdrawalRecord", "at": self.clock(), "consents": sorted(self.revocations())})

    def revocations(self):
        return self.store.all("revocation")


def check_head(head, bits, public, now, max_age):
    if not verify(public, head) or sha(bits) != head["listHash"]:
        raise ConsentError("status list signature is wrong")
    if now - head["issuedAt"] > max_age:
        raise ConsentError("status list is stale")
