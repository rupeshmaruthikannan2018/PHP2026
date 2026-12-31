"""What was made from what, as OpenLineage events for a data catalogue. It names no person."""

import json
import uuid
from datetime import datetime, timezone

from .bundle import step_key
from .contract import contract_hash

PRODUCER = "urn:consenttrace"
EVENT = "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent"


def _facet(kind, **values):
    return {"_producer": PRODUCER, "_schemaURL": f"urn:consenttrace:facet:{kind}:1", **values}


def events(run):
    """One finished job per model part and release, and one per synthetic set."""
    co, out = run.coordinator, []
    contract, mark = co.contract, contract_hash(co.contract)
    space = f"consenttrace/{contract['id']}"

    def add(name, entry, steps, output):
        used = {r["provider"] for e in steps for r in e["receipts"]}
        out.append({
            "eventType": "COMPLETE", "producer": PRODUCER, "schemaURL": EVENT,
            "eventTime": datetime.fromtimestamp(entry["at"], timezone.utc).isoformat(),
            "run": {"runId": str(uuid.uuid5(uuid.NAMESPACE_URL, f"{space}/{entry['index']}/{name}")), "facets": {
                "consentTrace_training": _facet(
                    "training", contract=mark, purpose=contract["purpose"]["text"], logEntry=entry["index"],
                    withdrawalList=max(r["headSeq"] for e in steps for r in e["receipts"]), epsilon=entry.get("epsilon"), steps=len(steps))}},
            "job": {"namespace": space, "name": name, "facets": {}},
            "inputs": [{"namespace": f"{space}/{p}", "name": "consented-records", "facets": {
                "consentTrace_batches": _facet("batches", batches=[
                    {"step": step_key(e), "root": r["batchRoot"]} for e in steps for r in e["receipts"] if r["provider"] == p])}}
                       for p in sorted(used)],
            "outputs": [{"namespace": space, "name": output, "facets": {}}]})

    chain = {}
    for e in co.log:
        if e["type"] == "Round":
            chain.setdefault(e["shard"], {})[e["round"]] = e
        elif e["type"] == "Rollback":
            chain[e["shard"]] = {r: v for r, v in chain.get(e["shard"], {}).items() if r <= e["toRound"]}
        elif e["type"] == "Synthetic":
            add("synthesise", e, [e], f"synthetic-{e['run']}")
        elif e["type"] == "Release":
            for part, fingerprint in sorted(e["models"].items()):
                steps = [v for _, v in sorted(chain[int(part)].items())]
                add(f"train-part-{int(part) + 1}", e, steps, f"model-part-{int(part) + 1}@{fingerprint[:16]}")
    return out


def encode(run):
    return "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events(run)).encode()
