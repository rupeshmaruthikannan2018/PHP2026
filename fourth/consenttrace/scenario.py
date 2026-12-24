"""Sets up a complete run: the parties, their contract, the consents and the data."""

import random
import secrets
import time
from pathlib import Path

from .consent import TRAINING_PURPOSE, ConsentManager
from .contract import sign_contract
from .coordinator import Coordinator
from .crypto import sha
from .demo_data import SCENARIOS, load_rows, make_identity, make_note
from .provider import Provider
from .store import Store

DAY = 86400

DEFAULTS = {
    "training": {"shards": 4, "rounds": 60, "learningRate": 2.0, "l2": 0.0005,
                 "fixedPoint": 2**24},
    "privacy": {"unit": "one person's consent at one provider", "clip": 1.0,
                "noiseMultiplier": 4.0, "sampleRate": 0.1, "delta": 1e-5, "epsilonCap": 3.0},
    "synthetic": {"bins": 12, "rows": 2000, "noiseMultiplier": 8.0},
    "consent": {"maxListAgeSeconds": 300, "clockSkewSeconds": 2},
}


class Run:
    """One scenario on disk. Every party keeps its own store."""

    def __init__(self, folder, scenario, clock=time.time):
        self.scenario = scenario
        self.spec = SCENARIOS[scenario]
        self.folder = Path(folder) / scenario
        self.folder.mkdir(parents=True, exist_ok=True)
        self.clock = lambda: round(clock(), 3)
        self.stores = {}
        self.manager = ConsentManager("consent-manager", self._store("consent-manager"), self.clock)
        self.providers = [Provider(n, self._store(n), self.clock) for n in self.spec["providers"]]
        self.coordinator = Coordinator(self.spec["consumer"], self._store("consumer"), self.clock)
        self.coordinator.connect(self.manager, self.providers)

    def _store(self, name):
        self.stores[name] = Store(self.folder / f"{name}.db")
        return self.stores[name]

    def close(self):
        for store in self.stores.values():
            store.close()

    @property
    def ready(self):
        return self.coordinator.last_release() is not None

    def terms(self, people, overrides=None):
        s, overrides = self.spec, overrides or {}
        parts = {k: {**v, **overrides.get(k, {})} for k, v in DEFAULTS.items()}
        # Set from the agreed size of the project, not from a count of the data.
        parts["training"].setdefault("lotSize", round(
            people * 0.7 * parts["privacy"]["sampleRate"] / parts["training"]["shards"], 3))
        fields = [f["name"] for f in s["features"]] + [s["label"]["name"], "note"]
        return {
            "type": "ElectronicContract", "version": "1.0",
            "id": f"{self.scenario}-{secrets.token_hex(4)}", "createdAt": self.clock(),
            "title": s["title"],
            "purpose": {"code": TRAINING_PURPOSE, "text": s["purpose"]},
            "consumer": {"id": s["consumer"], "key": self.coordinator.signer.public},
            "providers": [p.identity() for p in self.providers],
            "consentManager": {"id": self.manager.name, "key": self.manager.public},
            "features": s["features"], "label": s["label"], "consentFields": sorted(fields),
            "model": "logistic regression, mean of the shard models", **parts,
        }

    def set_up(self, limit=None, overrides=None, seed=7):
        """Sign the contract, collect consents, and ingest. Returns where the rows came from."""
        rows, origin = load_rows(self.scenario, limit, seed)
        terms = self.terms(len(rows), overrides)
        signers = {p.name: p.signer for p in self.providers}
        signers[self.spec["consumer"]] = self.coordinator.signer
        contract = sign_contract(terms, signers)
        for provider in self.providers:
            provider.accept(contract)
        self.coordinator.start(contract)
        self._ingest(rows, contract, random.Random(seed))
        self.coordinator.store.put("meta", "origin", {"rows": origin, "people": len(rows)})
        return origin

    def _ingest(self, rows, contract, rng):
        now = self.clock()
        requests, slots, revoke = [], [], []
        notice = {"id": "notice-1", "language": "en", "hash": sha(
            f"We ask to use these fields to: {contract['purpose']['text']}".encode())}
        intake = {p.name: [] for p in self.providers}
        for i, record in enumerate(rows):
            person = make_identity(rng)
            name = self.providers[i % len(self.providers)].name
            row = {"identity": person, "record": record, "consent": None,
                   "note": make_note(self.scenario, record, person, rng)}
            intake[name].append(row)
            kind = rng.random()
            if kind < 0.04:
                continue  # never asked, or said no
            age = record.get("age") or record.get("Age") or 30
            request = {
                "provider": name, "consumer": contract["consumer"]["id"],
                "principal": secrets.token_hex(16), "purpose": TRAINING_PURPOSE,
                "fields": contract["consentFields"], "created_at": now - 30 * DAY,
                "expires_at": now + 335 * DAY, "notice": notice, "adult": age >= 18}
            if kind < 0.08:
                request["purpose"] = "CAREMGT" if self.scenario == "health" else "LOANSERVICE"
            elif kind < 0.11:
                request["fields"] = contract["consentFields"][1:]
            elif kind < 0.13:
                request["expires_at"] = now - DAY
            elif kind < 0.15:
                revoke.append(len(requests))
            requests.append(request)
            slots.append(row)
        consents = self.manager.issue_many(requests)
        for row, consent in zip(slots, consents):
            row["consent"] = consent
        self.manager.revoke([consents[i]["consentId"] for i in revoke])
        head, bits = self.manager.latest()
        for provider in self.providers:
            provider.ingest(intake[provider.name], head, bits)
