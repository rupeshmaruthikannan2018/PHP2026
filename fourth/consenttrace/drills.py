"""Cheating attempts run against a copy of the evidence, to show the checker catches them."""

from . import verify
from .crypto import b64, unb64


def _first_batch(b):
    for e in b["log"]:
        if e["type"] == "Round" and str(e["index"]) in b["payloads"]:
            for r in e["receipts"]:
                key = f"{e['shard']}/{e['round']}/{e['gen']}"
                if b["batches"][r["provider"]][key]:
                    return e, r["provider"], key
    raise ValueError("no batch to tamper with")


def hide_person(b):
    _, provider, key = _first_batch(b)
    units = b["batches"][provider][key]
    b["batches"][provider] = {**b["batches"][provider], key: units[1:]}


def extend_consent(b):
    cid, c = next(iter(b["consents"].items()))
    longer = {**c["permission"], "expiresAt": c["permission"]["expiresAt"] + 86400}
    b["consents"] = {**b["consents"], cid: {**c, "permission": longer}}


def change_update(b):
    e, provider, _ = _first_batch(b)
    raw = bytearray(unb64(b["payloads"][str(e["index"])][provider]))
    raw[0] ^= 1
    b["payloads"] = {**b["payloads"], str(e["index"]): {
        **b["payloads"][str(e["index"])], provider: b64(bytes(raw))}}


def swap_model(b):
    shard, w = next(iter(b["served"].items()))
    b["served"] = {**b["served"], shard: [w[0] + 0.01, *w[1:]]}


def forge_inspection(b):
    first = b["inspections"][0]
    b["inspections"] = [{**first, "correct": {**first["correct"], "9/9/9": "0"}},
                        *b["inspections"][1:]]


def delete_entry(b):
    b["log"] = b["log"][:5] + b["log"][6:]


DRILLS = [
    ("Remove one person from a batch's list", hide_person),
    ("Extend a consent by one day", extend_consent),
    ("Change one bit of a logged update", change_update),
    ("Serve slightly different model weights", swap_model),
    ("Edit the auditor's inspection report", forge_inspection),
    ("Delete one entry from the training log", delete_entry),
]


def run(bundle, trust):
    results = []
    for title, tamper in DRILLS:
        copy = dict(bundle)  # each drill replaces only the parts it changes
        copy["batches"] = dict(bundle["batches"])
        try:
            tamper(copy)
        except (ValueError, StopIteration):
            results.append({"title": title, "caught": None, "by": "nothing to tamper with"})
            continue
        failed = [c["check"] for c in verify.check(copy, trust).checks if c["problems"]]
        results.append({"title": title, "caught": bool(failed), "by": failed[0] if failed else ""})
    return results
