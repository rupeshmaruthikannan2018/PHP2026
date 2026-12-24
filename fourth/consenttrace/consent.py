"""Consent artefacts, and the consent manager that signs, tracks and revokes them.

The artefact follows the field groups of MeitY's Electronic Consent Framework and the
ABDM consent artefact: parties, purpose, data, permission, validity and signature. Those
specifications define no purpose for model training, so `AITRAIN` below is our extension.
"""

import secrets

from .crypto import Signer, b64, digest, sha, verify

TRAINING_PURPOSE = "AITRAIN"
MIN_LIST_BITS = 131072  # the W3C Bitstring Status List minimum, so one index hides in a crowd


class ConsentError(Exception):
    pass


def build_artefact(*, provider, consumer, manager, principal, purpose, fields, created_at,
                   expires_at, notice, status_index, adult=True, guardian=None,
                   uses=("federated", "synthetic")):
    return {
        "type": "ConsentArtefact",
        "version": "1.0",
        "consentId": secrets.token_hex(16),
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
    if not artefact["principal"]["adult"] and not artefact["principal"]["guardian"]:
        return "guardian"
    if not artefact["permission"]["validFrom"] <= now < artefact["permission"]["expiresAt"]:
        return "expired"
    return None


def is_revoked(bits, index):
    return bool(bits[index // 8] >> (7 - index % 8) & 1)


class ConsentManager:
    """Signs consent artefacts and publishes one signed revocation list for everybody.

    Each new list head also signs the current length and hash of the training log. That
    fixes the order of batches and revocations without trusting the trainer's clock.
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
        self._heads = sorted(store.all("head").values(), key=lambda h: h["seq"])
        self._anchor = lambda: None

    @property
    def public(self):
        return self.signer.public

    def anchor_to(self, log_head):
        """`log_head` returns the training log's {length, hash}, signed into each head."""
        self._anchor = log_head

    def _free_index(self):
        if len(self._used) >= self.capacity:
            raise ConsentError("status list is full")
        while True:
            index = secrets.randbelow(self.capacity)
            if index not in self._used:
                self._used.add(index)
                return index

    def issue_many(self, requests):
        """Sign a batch of consents. Each request is build_artefact's per-person arguments."""
        out = []
        for request in requests:
            if not request.get("notice", {}).get("hash"):
                raise ConsentError("a consent needs the notice that was shown")
            artefact = build_artefact(
                manager=self.name, status_index=self._free_index(), **request)
            out.append(self.signer.sign(artefact))
        self.store.put_many("artefact", [(a["consentId"], a) for a in out])
        self._artefacts.update((a["consentId"], a) for a in out)
        return out

    def revoke(self, consent_ids):
        """Withdraw consents and publish a new head at once. Withdrawal is never undone."""
        unknown = [c for c in consent_ids if c not in self._artefacts]
        if unknown:
            raise ConsentError(f"unknown consent {unknown[0]}")
        events = []
        for consent_id in consent_ids:
            index = self._artefacts[consent_id]["statusIndex"]
            if not is_revoked(self._bits, index):
                self._bits[index // 8] |= 1 << (7 - index % 8)
                events.append((consent_id, {"consentId": consent_id, "at": self.clock()}))
        self.store.put("list", "current", self._bits.hex())
        self.store.put_many("revocation", events)
        return self.publish()

    def publish(self):
        bits = bytes(self._bits)
        previous = self._heads[-1] if self._heads else None
        head = self.signer.sign({
            "type": "StatusHead",
            "seq": previous["seq"] + 1 if previous else 0,
            "prev": digest(previous) if previous else None,
            "issuedAt": self.clock(),
            "listHash": sha(bits),
            "listBits": self.capacity,
            "logAnchor": self._anchor(),
        })
        if not previous or previous["listHash"] != head["listHash"]:
            self.store.put("snapshot", head["listHash"], b64(bits))
        self.store.put("head", head["seq"], head)
        self._heads.append(head)
        return head

    def latest(self):
        """The newest head with its list. Everyone gets the same answer, so asking
        does not tell the consent manager whose data is being trained on."""
        return self._heads[-1], bytes(self._bits)

    def heads(self):
        return list(self._heads)

    def snapshots(self):
        return self.store.all("snapshot")

    def artefact(self, consent_id):
        return self._artefacts.get(consent_id)

    def revocations(self):
        return self.store.all("revocation")


def check_head(head, bits, public, now, max_age):
    if not verify(public, head) or sha(bits) != head["listHash"]:
        raise ConsentError("status list signature is wrong")
    if now - head["issuedAt"] > max_age:
        raise ConsentError("status list is stale")
