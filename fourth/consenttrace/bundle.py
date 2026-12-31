"""Evidence files: one for an auditor, one for a single person."""

import gzip
import json

from .contract import contract_hash


def trust_file(run):
    """The public keys an auditor should obtain separately and pin."""
    contract = run.coordinator.contract
    return {"consentManager": contract["consentManager"]["key"],
            "coordinator": contract["consumer"]["key"], "auditor": contract["auditor"]["key"],
            "contract": contract_hash(contract)}


def step_key(entry):
    if entry["type"] == "Synthetic":
        return f"synthetic/{entry['run']}"
    return f"{entry['shard']}/{entry['round']}/{entry['gen']}"


def audit_bundle(run):
    """Everything needed to check a run offline. Holds pseudonyms, but no personal records."""
    coordinator, manager = run.coordinator, run.manager
    anchor = manager.latest()[0]["logAnchor"]
    if (anchor or {}).get("length") != len(coordinator.log):
        manager.publish()  # so the manager's signature covers the log up to its last entry
    run.fresh_list()  # the newest list dates this file
    steps = [step_key(e) for e in coordinator.log if e["type"] in ("Round", "Synthetic")]
    steps += [e["scoring"][0]["step"] for e in coordinator.log if e.get("scoring")]
    parts = {p.name: p.evidence(steps) for p in run.providers}
    used = sorted({leaf["consentId"] for part in parts.values()
                   for leaf in part["leaves"].values()})
    heads, consents = manager.heads(), manager.versions(used)
    shown = {c["notice"]["hash"] for c in consents.values()}
    return {
        "format": "consenttrace-audit/3",
        "contract": coordinator.contract,
        "keys": trust_file(run),
        "heads": heads,
        "lists": manager.snapshots(),
        "log": coordinator.log,
        "payloads": coordinator.store.all("payload"),
        "served": coordinator.store.get("served", "models"),
        "consents": consents,
        "notices": {k: v for k, v in manager.notices().items() if k in shown},
        "leaves": {n: part["leaves"] for n, part in parts.items()},
        "batches": {n: part["batches"] for n, part in parts.items()},
        "inspections": run.auditor.reports(),
    }


def personal_receipt(run, consent_id):
    """What one person can check alone: their batches, with no one else's identifiers."""
    coordinator, manager = run.coordinator, run.manager
    versions = manager.history(consent_id)
    artefact = versions[-1] if versions else None
    provider = coordinator.providers.get(artefact["dataProvider"]) if artefact else None
    if provider is None:
        return None
    provider = next(p for p in run.providers if p.name == provider.name)
    unit = artefact["principal"]["ref"]
    live = {step_key(e) for done in coordinator.lineage().values() for e in done.values()}
    synthetic = coordinator.live_synthetic()
    if synthetic:
        live.add(step_key(synthetic))
    mine, uses = set(provider.batches_of(unit)), []
    for entry in coordinator.log:
        step = entry["scoring"][0]["step"] if entry.get("scoring") else step_key(entry) if entry["type"] in ("Round", "Synthetic") else None
        if step in mine:
            leaf, proof = provider.proof(step, unit)
            receipt = next(r for r in entry.get("receipts") or entry["scoring"] if r["provider"] == provider.name)
            uses.append({"step": step, "inCurrentModel": step in live,
                         "leaf": leaf, "proof": proof, "receipt": receipt})
    used = sorted(u["step"] for u in uses if u["inCurrentModel"])
    # Steps the provider ran that never became part of any model, because something failed.
    abandoned = sorted(mine - {u["step"] for u in uses})
    return {
        "format": "consenttrace-person/4", "contract": coordinator.contract,
        "keys": trust_file(run), "consent": artefact,
        "notice": manager.notices().get(artefact["notice"]["hash"]),
        "versions": versions, "removal": run.auditor.certificate(artefact["consentId"]),
        "revokedAt": manager.revoked_at(artefact["consentId"]),
        "custody": provider.custody(unit), "uses": uses, "abandoned": abandoned,
        # Without these, a receipt could quietly leave a step out.
        "statements": {
            "provider": provider.statement(unit, artefact["consentId"]),
            "consentManager": manager.statement(artefact["consentId"]),
            "modelBuilder": coordinator.signer.sign({
                "type": "ModelStatement", "contract": contract_hash(coordinator.contract),
                "consentId": artefact["consentId"], "steps": used, "abandoned": abandoned,
                "at": coordinator.clock()})},
    }


def encode(obj, compress):
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
    return gzip.compress(data, 6) if compress else data


def write(path, obj):
    with open(path, "wb") as f:
        f.write(encode(obj, str(path).endswith(".gz")))
