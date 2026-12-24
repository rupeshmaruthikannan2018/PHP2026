"""Evidence files: one for an auditor, one for a single person."""

import gzip
import json

from .contract import contract_hash
from .crypto import digest


def trust_file(coordinator, manager):
    """The public keys an auditor should obtain separately and pin."""
    return {"consentManager": manager.public, "coordinator": coordinator.signer.public,
            "contract": contract_hash(coordinator.contract)}


def audit_bundle(coordinator, manager):
    """Everything needed to check a run offline. Holds pseudonyms, but no personal records."""
    leaves, batches, used = {}, {}, set()
    for name, provider in coordinator.providers.items():
        leaves[name], batches[name] = {}, {}
        for entry in coordinator.log:
            if entry["type"] not in ("Round", "Synthetic"):
                continue
            key = step_key(entry)
            batches[name][key] = [v["unit"] for v in provider.leaves(key)]
            for leaf in provider.leaves(key):
                leaves[name][leaf["unit"]] = leaf
                used.add(leaf["consentId"])
    heads = manager.heads()
    wanted = {h["listHash"] for h in heads}
    return {
        "format": "consenttrace-audit/1",
        "contract": coordinator.contract,
        "keys": trust_file(coordinator, manager),
        "heads": heads,
        "lists": {k: v for k, v in manager.snapshots().items() if k in wanted},
        "log": coordinator.log,
        "payloads": coordinator.store.all("payload"),
        "served": coordinator.store.get("served", "models"),
        "consents": {c: manager.artefact(c) for c in sorted(used)},
        "leaves": leaves,
        "batches": batches,
    }


def step_key(entry):
    if entry["type"] == "Synthetic":
        return f"synthetic/{entry['run']}"
    return f"{entry['shard']}/{entry['round']}/{entry['gen']}"


def personal_receipt(coordinator, manager, consent_id):
    """What one person can check alone: their batches, with no one else's identifiers."""
    artefact = manager.artefact(consent_id)
    provider = coordinator.providers.get(artefact["dataProvider"]) if artefact else None
    if provider is None:
        return None
    unit = artefact["principal"]["ref"]
    live = {step_key(e) for done in coordinator.lineage().values() for e in done.values()}
    synthetic = coordinator.live_synthetic()
    if synthetic:
        live.add(step_key(synthetic))
    head, _ = manager.latest()
    uses = []
    for entry in coordinator.log:
        if entry["type"] not in ("Round", "Synthetic"):
            continue
        found = provider.proof(step_key(entry), unit)
        if found:
            receipt = next(r for r in entry["receipts"] if r["provider"] == provider.name)
            uses.append({"step": step_key(entry), "inCurrentModel": step_key(entry) in live,
                         "leaf": found[0], "proof": found[1], "receipt": receipt})
    return {
        "format": "consenttrace-person/1", "contract": coordinator.contract,
        "keys": trust_file(coordinator, manager), "consent": artefact,
        "revokedAt": (manager.revocations().get(consent_id) or {}).get("at"),
        "recordHeld": provider.holds(unit), "latestHead": digest(head), "uses": uses,
    }


def write(path, obj):
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
    with open(path, "wb") as f:
        f.write(gzip.compress(data, 6) if str(path).endswith(".gz") else data)
