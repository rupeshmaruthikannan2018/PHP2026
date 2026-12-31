#!/usr/bin/env python3
"""Independent checker for ConsentTrace evidence files.

This file imports nothing from the rest of the project, on purpose: an auditor can read
it, copy it elsewhere and run it with only Python and the `cryptography` package.

    python verify.py audit.json.gz --trust trust.json
    python verify.py my-receipt.json --trust trust.json
"""

import argparse
import base64
import gzip
import hashlib
import json
import math
import struct
import sys
import time
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

DOMAIN = b"consenttrace/v1\x00"
MAX_BYTES = 2 * 1024**3
GUARDIAN_CHECKS = ("details already held", "details provided", "authorised token", "digital locker")
DAY = 86400
# What no evidence file can show. Printed with every result, so that a pass is not read as more than it is.
NOT_CHECKED = (
    "that the person who agreed is who they say they are, and that the source wrote down the truth",
    "that nobody at a provider, together with the auditor, certified a false step",
    "copies outside this system: exports, backups, or a model somebody took earlier",
    "whether the law allows this use. That is a lawyer's judgement")
ORDERS = tuple(range(2, 65)) + (80, 96, 128, 192, 256)


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(obj):
    return sha(DOMAIN + canonical(obj))


def signed_by(public, obj, sig=None):
    if sig is None:
        sig = obj.get("sig", "")
        obj = {k: v for k, v in obj.items() if k != "sig"}
    try:
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public, validate=True))
        key.verify(base64.b64decode(sig, validate=True), DOMAIN + canonical(obj))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def leaf_hash(obj):
    return hashlib.sha256(b"\x00" + canonical(obj)).digest()


def node(left, right):
    return hashlib.sha256(b"\x01" + left + right).digest()


def merkle_root(hashes):
    if not hashes:
        return hashlib.sha256(b"").digest()
    if len(hashes) == 1:
        return hashes[0]
    k = 1
    while k * 2 < len(hashes):
        k *= 2
    return node(merkle_root(hashes[:k]), merkle_root(hashes[k:]))


def weights_hash(values):
    return sha(b"weights\x00" + struct.pack(f"<{len(values)}d", *map(float, values)))


def revoked(bits, index):
    return bool(bits[index // 8] >> (7 - index % 8) & 1)


def shard_of(contract_id, unit, shards):
    return int(digest(["shard", contract_id, unit])[:8], 16) % shards


def rdp(q, sigma, a):
    if q == 1:
        return a / (2 * sigma**2)
    terms = [math.lgamma(a + 1) - math.lgamma(k + 1) - math.lgamma(a - k + 1)
             + (a - k) * math.log1p(-q) + k * math.log(q) + (k * k - k) / (2 * sigma**2)
             for k in range(a + 1)]
    top = max(terms)
    return max(0.0, (top + math.log(sum(math.exp(t - top) for t in terms))) / (a - 1))


def epsilon(events, delta):
    events = [e for e in events if e[2]]
    if not events:
        return 0.0
    return max(0.0, min(
        sum(n * rdp(q, s, a) for q, s, n in events)
        + math.log1p(-1 / a) - math.log(delta * a) / (a - 1) for a in ORDERS))


def feature_count(contract):
    return 1 + sum(len(f["values"]) if "values" in f else 1 for f in contract["features"])


def starting_weights(contract):
    columns, model = feature_count(contract), contract["model"]
    if model["kind"] == "logistic":
        return [0.0] * columns
    n = (columns + 1) * model["hidden"] + 1
    return [0.5 * (int(sha(f"{model['seed']}/{i}".encode())[:13], 16) / 2**52) - 0.25
            for i in range(n)]


def consent_refusal(consent, contract, provider, at, use):
    if consent["purpose"] != contract["purpose"]["code"]:
        return "purpose does not match the contract"
    if consent["dataProvider"] != provider or consent["dataConsumer"] != contract["consumer"]["id"]:
        return "names other parties"
    if not set(contract["consentFields"]) <= set(consent["fields"]):
        return "does not cover every field used"
    if use not in consent["permission"]["uses"]:
        return f"does not allow {use} use"
    if not consent["principal"]["adult"]:
        guardian = consent["principal"]["guardian"] or {}
        if not contract["children"]["allowed"]:
            return "belongs to a child, which the contract does not allow"
        if not guardian.get("ref") or guardian.get("adult") is not True or guardian.get(
                "verifiedBy") not in GUARDIAN_CHECKS:
            return "belongs to a child without a verified guardian"
    if not consent["permission"]["validFrom"] <= at < consent["permission"]["expiresAt"]:
        return "was not in force at that time"
    return None


class Report:
    def __init__(self):
        self.checks, self.as_of, self.pinned = [], None, False

    def section(self, title):
        self.checks.append({"check": title, "count": 0, "problems": []})

    def test(self, ok, problem):
        current = self.checks[-1]
        current["count"] += 1
        if not ok:
            current["problems"].append(problem)
        return ok

    @property
    def ok(self):
        return all(not c["problems"] for c in self.checks)

    def as_dict(self):
        return {"ok": self.ok, "asOf": self.as_of, "pinned": self.pinned, "notChecked": NOT_CHECKED, "checks": [
            {**c, "problems": c["problems"][:20], "problemCount": len(c["problems"])}
            for c in self.checks]}


def check_contract(contract, keys, trust, report):
    report.section("Contract is signed by every party")
    terms = {k: v for k, v in contract.items() if k != "signatures"}
    pinned = trust or keys
    report.pinned = trust is not None
    report.test(keys == pinned, "the keys inside this file are not the ones you were given")
    report.test(digest(terms) == pinned["contract"], "contract is not the expected one")
    report.test(contract["consentManager"]["key"] == pinned["consentManager"],
                "consent manager key is not the expected one")
    report.test(contract["consumer"]["key"] == pinned["coordinator"],
                "coordinator key is not the expected one")
    report.test(contract["auditor"]["key"] == pinned["auditor"],
                "auditor key is not the expected one")
    everyone = [contract["consumer"], contract["auditor"], *contract["providers"]]
    report.test(len({p["key"] for p in everyone} | {contract["consentManager"]["key"]})
                == len(everyone) + 1, "two parties share a key, so they are not independent")
    for party in everyone:
        report.test(signed_by(party["key"], terms, contract["signatures"].get(party["id"], "")),
                    f"{party['id']} did not sign the contract")
    return digest(terms)


def check_audit(b, trust=None):
    """Check a whole run. Returns a Report."""
    report = Report()
    contract = b["contract"]
    chash = check_contract(contract, b["keys"], trust, report)
    manager_key = contract["consentManager"]["key"]
    provider_keys = {p["id"]: p["key"] for p in contract["providers"]}
    training, privacy = contract["training"], contract["privacy"]
    log, heads = b["log"], b["heads"]

    report.section("Revocation lists are signed, in order, and never undone")
    lists, before = {}, None
    for i, h in enumerate(heads):
        report.test(signed_by(manager_key, h), f"list {i} has a bad signature")
        report.test(h["seq"] == i and h["prev"] == (digest(heads[i - 1]) if i else None),
                    f"list {i} does not follow the one before it")
        raw = base64.b64decode(b["lists"].get(h["listHash"], ""))
        report.test(sha(raw) == h["listHash"], f"list {i} does not match its hash")
        lists[i] = raw
        if before is not None and before != raw:
            old, new = int.from_bytes(before, "big"), int.from_bytes(raw, "big")
            report.test(old & new == old, f"list {i} un-revokes a consent")
        report.test(i == 0 or h["issuedAt"] >= heads[i - 1]["issuedAt"],
                    f"list {i} is dated before the one it follows")
        before = raw
    if not report.test(bool(heads), "there are no revocation lists"):
        return report
    report.as_of = heads[-1]["issuedAt"]

    report.section("Training log is an unbroken signed chain")
    for i, e in enumerate(log):
        report.test(signed_by(contract["consumer"]["key"], e), f"entry {i} has a bad signature")
        report.test(e["index"] == i and e["prev"] == (digest(log[i - 1]) if i else None),
                    f"entry {i} does not follow the one before it")
    report.test(bool(log) and log[0]["type"] == "Start" and log[0]["contract"] == chash,
                "the log does not start with this contract")

    report.section("Batches ran after the revocation list they cite, and before the next")
    skew = contract["consent"]["clockSkewSeconds"]
    # Each list signs the log length at that moment, so order does not rest on any clock.
    starts = []
    for h in heads:
        a = h["logAnchor"]
        starts.append(a["length"] if a else 0)
        if a:
            report.test(0 < a["length"] <= len(log) and digest(log[a["length"] - 1]) == a["hash"],
                        f"the log was changed after list {h['seq']} was signed")
    report.test(starts[-1] == len(log), "the end of the log is missing, or was never registered")
    steps = [e for e in log if e["type"] in ("Round", "Synthetic")]
    for e in steps:
        for r in e["receipts"]:
            seq, where = r["headSeq"], f"entry {e['index']} from {r['provider']}"
            if not report.test(0 <= seq < len(heads) and r["headHash"] == digest(heads[seq]),
                               f"{where} cites an unknown list"):
                continue
            following = heads[seq + 1] if seq + 1 < len(heads) else None
            report.test(starts[seq] <= e["index"]
                        and (following is None or e["index"] < starts[seq + 1]),
                        f"{where} ignored a newer revocation list")
            report.test(heads[seq]["issuedAt"] - skew <= r["at"]
                        and (following is None or r["at"] <= following["issuedAt"] + skew)
                        and r["at"] - heads[seq]["issuedAt"]
                        <= contract["consent"]["maxListAgeSeconds"] + skew,
                        f"{where} is dated outside the life of its list")

    report.section("Every consent used is signed by the consent manager")
    good = {}
    for cid, c in b["consents"].items():
        good[cid] = report.test(c["consentId"] == cid and signed_by(manager_key, c),
                                f"consent {cid[:12]} has a bad signature")
    consent_hash = {cid: digest(c) for cid, c in b["consents"].items()}

    report.section("Every consent names the notice that was shown")
    for key, notice in b["notices"].items():
        report.test(digest(notice) == key, f"notice {key[:12]} was changed")
    for cid, c in b["consents"].items():
        report.test(c["notice"]["hash"] in b["notices"], f"consent {cid[:12]} has no notice")

    report.section("Every person in every batch had a live, matching consent")
    leaf_hashes = {(p, u): leaf_hash(leaf) for p, t in b["leaves"].items() for u, leaf in t.items()}
    seen, participation, traced, choices = set(), {}, 0, []
    for e in steps:
        synthetic = e["type"] == "Synthetic"
        key = f"synthetic/{e['run']}" if synthetic else f"{e['shard']}/{e['round']}/{e['gen']}"
        report.test(key not in seen, f"step {key} appears twice")
        seen.add(key)
        names = [r["provider"] for r in e["receipts"]]
        report.test(names == sorted(set(names)) and set(names) <= set(provider_keys)
                    and len(names) >= training["minProviders"]
                    and all(r["participants"] == names for r in e["receipts"]),
                    f"step {key} does not have one receipt per participant")
        for r in e["receipts"]:
            where = f"step {key} from {r['provider']}"
            shape = {"run": e["run"], "type": "SyntheticReceipt"} if synthetic else {
                "shard": e["shard"], "round": e["round"], "gen": e["gen"],
                "weightsIn": e["weightsIn"], "type": "BatchReceipt"}
            report.test(signed_by(provider_keys.get(r["provider"], ""), r)
                        and r["contract"] == chash
                        and all(r.get(k) == v for k, v in shape.items()),
                        f"{where} has a receipt that does not hold")
            refs = b["batches"].get(r["provider"], {}).get(key, [])
            table = b["leaves"].get(r["provider"], {})
            if not report.test(all(i in table for i in refs)
                               and len({table[i]["unit"] for i in refs}) == len(refs)
                               and merkle_root([leaf_hashes[r["provider"], i] for i in refs]).hex()
                               == r["batchRoot"], f"{where} does not match its list of people"):
                continue
            bits = lists.get(r["headSeq"], b"")
            for i in refs:
                leaf = table[i]
                u, c = leaf["unit"], b["consents"].get(leaf["consentId"])
                if not report.test(c is not None and good[leaf["consentId"]]
                                   and c["principal"]["ref"] == u
                                   and leaf["consentHash"] == consent_hash[leaf["consentId"]],
                                   f"{where}: person {u[:12]} has no valid consent on file"):
                    continue
                traced += 1
                why = consent_refusal(c, contract, r["provider"], r["at"],
                                      "synthetic" if synthetic else "federated")
                if c["statusIndex"] >= 8 * len(bits) or revoked(bits, c["statusIndex"]):
                    why = "was already revoked"
                report.test(why is None, f"{where}: consent {leaf['consentId'][:12]} {why}")
                if not synthetic:
                    choices.append((where, r["provider"], c, r["at"]))
                    report.test(shard_of(contract["id"], u, training["shards"]) == e["shard"],
                                f"{where}: person {u[:12]} is in the wrong shard")
                    participation[r["provider"], u] = participation.get((r["provider"], u), 0) + 1
    report.traced = traced

    report.section("Scoring used only people with a live consent, and nobody it was trained on")
    trained_on = set(participation)
    for e in (e for e in log if e["type"] == "Release"):
        report.test(contract["consent"].get("afterExpiry") is None or bool(e.get("scoring")), f"entry {e['index']} has no scoring receipts")
        for r in e.get("scoring") or ():
            where, seq = f"the scoring in entry {e['index']} at {r['provider']}", r["headSeq"]
            refs, table = b["batches"].get(r["provider"], {}).get(r["step"]), b["leaves"].get(r["provider"], {})
            if not report.test(signed_by(provider_keys.get(r["provider"], ""), r) and r["type"] == "ScoreReceipt" and r["contract"] == chash
                               and r["models"] == sorted(e["models"].values()) and 0 <= seq < len(heads)
                               and r["headHash"] == digest(heads[seq]) and starts[seq] <= e["index"]
                               and refs is not None and all(i in table for i in refs)
                               and merkle_root([leaf_hashes[r["provider"], i] for i in refs]).hex() == r["batchRoot"],
                               f"{where} does not hold"):
                continue
            for i in refs:
                leaf = table[i]
                c = b["consents"].get(leaf["consentId"])
                report.test(c is not None and good[leaf["consentId"]] and c["principal"]["ref"] == leaf["unit"]
                            and leaf["consentHash"] == consent_hash[leaf["consentId"]] and not revoked(lists[seq], c["statusIndex"])
                            and consent_refusal(c, contract, r["provider"], r["at"], "federated") is None,
                            f"{where} used a consent that did not allow it")
                report.test((r["provider"], leaf["unit"]) not in trained_on, f"{where} tested someone it was trained on")

    report.section("Each person's own use limit and latest choice were kept")
    newest, count = {}, {}
    for c in b["consents"].values():
        newest.setdefault(c["principal"]["ref"], []).append(c)
    for versions in newest.values():
        versions.sort(key=lambda c: c["createdAt"])
        report.test(all(new["replaces"] == old["consentId"] for old, new in zip(versions, versions[1:])),
                    f"the versions of consent {versions[-1]['consentId'][:12]} do not follow each other")
    for where, provider, c, at in choices:
        unit, limit = c["principal"]["ref"], c["permission"]["maxUses"]
        report.test(limit is None or count.get(unit, 0) < limit,
                    f"{where}: consent {c['consentId'][:12]} allows only {limit} training steps")
        count[unit] = count.get(unit, 0) + 1
        later = [v for v in newest[unit] if v["createdAt"] > c["createdAt"]]
        report.test(not later or at <= later[0]["createdAt"] + contract["consent"]["clockSkewSeconds"],
                    f"{where}: consent {c['consentId'][:12]} had been replaced")

    report.section("Model weights follow from the logged updates and nothing else")
    start = starting_weights(contract)
    live = {s: {} for s in range(training["shards"])}
    runs = dict.fromkeys(live, 0)
    synthetic_runs, live_synthetic, active = 0, None, set()
    for e in log:
        kind = e["type"]
        if kind in ("Round", "Discard"):
            runs[e["shard"]] = runs.get(e["shard"], 0) + 1
        if kind == "Round":
            done = live.get(e["shard"])
            if report.test(done is not None and e["round"] == len(done) + 1,
                           f"entry {e['index']} is out of order"):
                done[e["round"]] = e
        elif kind == "Rollback" and e["shard"] in live:
            live[e["shard"]] = {r: v for r, v in live[e["shard"]].items() if r <= e["toRound"]}
        elif kind == "Retire":
            live.pop(e["shard"], None)
        elif kind == "Release":
            active = {int(s) for s in e["models"]}
        elif kind == "Approval":
            about = next((r for r in log[:e["index"]] if r["index"] == e["release"]), {})
            report.test(about.get("type") == "Release" and e["releaseHash"] == digest(about) and bool(e["rules"]) and bool(e["by"]),
                        f"the approval in entry {e['index']} is not for a release in this log")
        elif kind == "Synthetic":
            synthetic_runs, live_synthetic = synthetic_runs + 1, e
        elif kind == "SyntheticDiscard":
            synthetic_runs += 1
        elif kind == "SyntheticWithdrawn":
            live_synthetic = None
        # A paused, rolled-back or dropped shard is out of use until the next release.
        if kind == "Pause":
            active -= set(e["shards"])
        elif kind in ("Rollback", "Retire"):
            active.discard(e["shard"])

    def summed(entry, size):
        payload = b["payloads"].get(str(entry["index"]), {})
        total = [0] * size
        for r in entry["receipts"]:
            raw = base64.b64decode(payload.get(r["provider"], ""))
            if not report.test(sha(raw) == r["update"] and len(raw) == 8 * size,
                               f"entry {entry['index']}: update from {r['provider']} was changed"):
                return None
            total = [(a + v) % 2**64 for a, v in zip(total, struct.unpack(f"<{size}Q", raw))]
        return [v - 2**64 if v >= 2**63 else v for v in total]

    keep = 1.0 - training["learningRate"] * training["l2"]
    step = training["learningRate"] / (training["lotSize"] * training["fixedPoint"])
    final = {}
    for shard, done in live.items():
        w = start
        for r in sorted(done):
            e = done[r]
            total = summed(e, len(start))
            if total is None or not report.test(
                    e["weightsIn"] == weights_hash(w), f"entry {e['index']} starts elsewhere"):
                w = None
                break
            w = [keep * a - step * g for a, g in zip(w, total)]
            if not report.test(weights_hash(w) == e["weightsOut"],
                               f"entry {e['index']} does not lead to its stated weights"):
                w = None
                break
        final[str(shard)] = w
    for r in live_synthetic["receipts"] if live_synthetic else ():
        raw = b["payloads"].get(str(live_synthetic["index"]), {}).get(r["provider"], "")
        report.test(sha(base64.b64decode(raw)) == r["update"],
                    f"the synthetic data totals from {r['provider']} were changed")
    release = next((e for e in reversed(log) if e["type"] == "Release"), None)
    served = b.get("served") or {}
    report.test(served == {str(s): final.get(str(s)) for s in active}
                and all(release["models"][s] == weights_hash(w) for s, w in served.items() if w)
                and all(len(live.get(s, {})) == training["rounds"] for s in active),
                "the served model is not the one this log produces")

    report.section("Nothing in use today depends on a revoked consent")
    now = lists[len(heads) - 1]
    in_use = [f"{s}/{r}/{e['gen']}" for s in active for r, e in live.get(s, {}).items()]
    if live_synthetic:
        in_use.append(f"synthetic/{live_synthetic['run']}")
    for key in in_use:
        bad = 0
        for p, table in b["batches"].items():
            for i in table.get(key, []):
                c = b["consents"].get(b["leaves"][p].get(i, {}).get("consentId"))
                bad += c is None or revoked(now, c["statusIndex"]) or (
                    key.startswith("synthetic/")
                    and "synthetic" not in newest[c["principal"]["ref"]][-1]["permission"]["uses"])
            if contract["consent"].get("afterExpiry") == "leave" and release and not key.startswith("synthetic/"):
                for i in table.get(key, []):
                    c = newest.get(b["leaves"][p].get(i, {}).get("unit"), [None])
                    end = max((v["permission"]["expiresAt"] for v in c if v and v["createdAt"] <= release["at"]), default=0)
                    report.test(end + skew > release["at"], f"step {key} went into a new release after a consent in it had run out")
        report.test(not bad, f"step {key} used {bad} since-ended consent(s) and is still in use")

    report.section("An independent auditor redid every step in use")
    correct = {}
    for r in b["inspections"]:
        if report.test(signed_by(contract["auditor"]["key"], r) and r["contract"] == chash,
                       "an inspection report has a bad signature"):
            correct.setdefault(r["provider"], {}).update(r["correct"])
    current = [e for s in active for e in live.get(s, {}).values()]
    for e in current + ([live_synthetic] if live_synthetic else []):
        key = (f"synthetic/{e['run']}" if e["type"] == "Synthetic"
               else f"{e['shard']}/{e['round']}/{e['gen']}")
        for r in e["receipts"]:
            report.test(correct.get(r["provider"], {}).get(key) == r["update"],
                        f"step {key} from {r['provider']} was not confirmed by the auditor")

    report.section("Privacy budget is within the contract")
    extra = [(1.0, contract["synthetic"]["noiseMultiplier"], synthetic_runs)]
    spent = max(epsilon([(privacy["sampleRate"], privacy["noiseMultiplier"], n), *extra],
                        privacy["delta"]) for n in runs.values())
    report.test(spent <= privacy["epsilonCap"], f"epsilon {spent:.2f} is over the cap")
    if release:
        report.test(release["epsilon"] <= privacy["epsilonCap"], "released over the cap")
    report.epsilon = spent
    report.auditor_epsilon = epsilon(
        [(1.0, privacy["noiseMultiplier"], max(participation.values(), default=0)), *extra],
        privacy["delta"])
    report.batches = sum(len(e["receipts"]) for e in steps)
    report.served = sorted(active)
    return report


def check_person(b, trust=None):
    """Check one person's receipt without learning about anyone else."""
    report = Report()
    contract, consent, versions = b["contract"], b["consent"], b["versions"]
    chash = check_contract(contract, b["keys"], trust, report)
    keys = {p["id"]: p["key"] for p in contract["providers"]}
    report.section("The consent is genuine, and so is every earlier version")
    report.test(bool(versions) and versions[-1] == consent, "the versions do not end with this consent")
    for i, v in enumerate(versions):
        report.test(signed_by(contract["consentManager"]["key"], v)
                    and v["principal"]["ref"] == consent["principal"]["ref"]
                    and v["replaces"] == (versions[i - 1]["consentId"] if i else None),
                    f"consent {v['consentId'][:12]} does not hold")
    report.test(digest(b["notice"]) == consent["notice"]["hash"], "this is not the notice shown")
    by_hash, trained = {digest(v): i for i, v in enumerate(versions)}, 0
    skew = contract["consent"]["clockSkewSeconds"]
    report.section("Each listed batch really contains this consent")
    for use in b["uses"]:
        r, leaf, value = use["receipt"], use["leaf"], leaf_hash(use["leaf"])
        for side, other in use["proof"]:
            other = bytes.fromhex(other)
            value = node(value, other) if side == "R" else node(other, value)
        report.test(signed_by(keys.get(r["provider"], ""), r) and r["contract"] == chash
                    and value.hex() == r["batchRoot"] and leaf["consentHash"] in by_hash
                    and leaf["unit"] == consent["principal"]["ref"],
                    f"step {use['step']} does not hold")
        report.test(b["revokedAt"] is None
                    or r["at"] <= b["revokedAt"] + skew,
                    f"step {use['step']} ran after the consent was withdrawn")
        i = by_hash.get(leaf["consentHash"])
        if i is None:
            continue
        report.test(i + 1 == len(versions) or r["at"] <= versions[i + 1]["createdAt"] + skew,
                    f"step {use['step']} used a consent that had been replaced")
        if r["type"] == "BatchReceipt":
            limit = versions[i]["permission"]["maxUses"]
            report.test(limit is None or trained < limit,
                        f"step {use['step']} went over the limit of {limit} training steps")
            trained += 1
    report.section("Each party signed that nothing is left out")
    said, mine = b["statements"], consent["consentId"]
    held, state, model = said["provider"], said["consentManager"], said["modelBuilder"]
    report.as_of = min(held["at"], state["at"], model["at"])
    report.test(signed_by(keys.get(consent["dataProvider"], ""), held) and held["type"] == "UseStatement"
                and held["contract"] == chash and held["consentId"] == mine
                and held["person"] == consent["principal"]["ref"]
                and held["steps"] == sorted([u["step"] for u in b["uses"]] + b["abandoned"])
                and held["custody"] == b["custody"],
                "the provider did not sign this list of steps, or where the record is")
    report.test(signed_by(contract["consentManager"]["key"], state) and state["type"] == "ConsentStatement"
                and state["consentId"] == mine and state["revokedAt"] == b["revokedAt"],
                "the consent manager did not sign this withdrawal state")
    report.test(signed_by(contract["consumer"]["key"], model) and model["type"] == "ModelStatement"
                and model["contract"] == chash and model["consentId"] == mine
                and model["abandoned"] == b["abandoned"] and model["steps"] == sorted(u["step"] for u in b["uses"] if u["inCurrentModel"]),
                "the model builder did not sign which steps are in today's model")
    if b["revokedAt"] is not None:
        report.section("After withdrawal, the data is out of use and out of the current model")
        report.test(b["custody"]["state"] != "in use", "the provider still uses the record")
        report.test(not any(u["inCurrentModel"] for u in b["uses"]),
                    "the current model still depends on this consent")
    if b["removal"]:
        report.section("The auditor signed that this person is not in the released model")
        proof = b["removal"]
        report.test(signed_by(contract["auditor"]["key"], proof)
                    and proof["type"] == "RemovalCertificate" and proof["contract"] == chash
                    and proof["consentId"] == consent["consentId"]
                    and proof["person"] == consent["principal"]["ref"]
                    and b["revokedAt"] is not None and proof["at"] >= b["revokedAt"] - skew,
                    "the proof of removal does not hold")
    return report


def answer_score(contract, models, values):
    """The averaged model's score for one person, worked out again from the weights."""
    row = [1.0]
    for f in contract["features"]:
        v = values.get(f["name"])
        if "values" in f:
            row += [1.0 if v == choice else 0.0 for choice in f["values"]]
        elif v is None:
            row.append(0.0)
        else:
            lo, hi = f["min"], f["max"]
            if f.get("log"):
                v, lo, hi = math.log1p(max(v, 0.0)), math.log1p(lo), math.log1p(hi)
            row.append(2 * (min(max(v, lo), hi) - lo) / (hi - lo) - 1)
    total = 0.0
    for w in models:
        if contract["model"]["kind"] == "logistic":
            z = math.fsum(a * x for a, x in zip(w, row))
        else:
            hidden, n = contract["model"]["hidden"], len(row)
            out = w[n * hidden:]
            z = out[hidden] + math.fsum(
                out[j] * math.tanh(math.fsum(row[i] * w[i * hidden + j] for i in range(n))) for j in range(hidden))
        total += 1 / (1 + math.exp(-min(max(z, -500), 500)))
    return total / len(models)


def check_answer(answer, b, trust=None):
    """Was this answer given by the released model that the evidence in `b` traces to its consents?"""
    report = check(b, trust)
    if not report.ok:
        return report
    report.section("The answer came from a released model whose batches are traced above")
    try:
        contract = b["contract"]
        release = next((e for e in b["log"] if e["type"] == "Release" and e["index"] == answer["release"]), None)
        report.test(signed_by(contract["consumer"]["key"], answer) and answer["type"] == "Answer"
                    and answer["contract"] == b["keys"]["contract"],
                    "the answer is not signed by the model builder")
        report.test(release is not None and len(answer["models"]) > 0 and answer["at"] >= release["at"]
                    and all(release["models"].get(s) == w for s, w in answer["models"].items()),
                    "the answer names a model that was not released")
        if contract.get("release", {}).get("approval"):
            report.test(release is not None and any(e["type"] == "Approval" and e["releaseHash"] == digest(release) and e["at"] <= answer["at"]
                                                    for e in b["log"]), "the model had not been approved when it gave this answer")
        now = {s: weights_hash(w) for s, w in (b.get("served") or {}).items() if w}
        if answer["models"] and all(now.get(s) == w for s, w in answer["models"].items()):  # else it was rebuilt since
            report.test(abs(answer_score(contract, [b["served"][s] for s in answer["models"]], answer["values"])
                            - answer["score"]) < 0.0002, "the model does not give this score")
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as error:
        report.test(False, f"malformed answer: {type(error).__name__}")
    return report


def check_clearance(b, trust=None):
    """Did everyone behind this training file have a live consent for it at that moment?"""
    report = Report()
    contract, c, consents = b["contract"], b["clearance"], b["consents"]
    chash = check_contract(contract, b["keys"], trust, report)
    manager = contract["consentManager"]["key"]
    report.section("The model builder signed this check of a training file")
    report.test(signed_by(contract["consumer"]["key"], c) and c["type"] == "Clearance" and c["contract"] == chash
                and c["purpose"] == contract["purpose"]["text"], "the clearance does not hold")
    report.as_of = c["at"]
    ids = sorted(v["consentId"] for v in consents)
    report.test(digest(ids) == c["consents"] and len(set(ids)) == c["people"], "these are not the consents that were cleared")
    report.test(len({v["principal"]["ref"] for v in consents}) == len(ids), "one person is counted twice")
    report.section("It relied on a fresh withdrawal list")
    head, raw, limits = b["head"], base64.b64decode(b["list"]), contract["consent"]
    report.test(signed_by(manager, head) and sha(raw) == head["listHash"] == c["listHash"] and head["seq"] == c["headSeq"],
                "the withdrawal list does not hold")
    report.test(-limits["clockSkewSeconds"] <= c["at"] - head["issuedAt"] <= limits["maxListAgeSeconds"],
                "the withdrawal list was too old")
    report.section("Every person had a live consent for this purpose")
    providers = {p["id"] for p in contract["providers"]}
    for v in consents:
        allowed, who = v["permission"], v["consentId"][:12]
        report.test(signed_by(manager, v) and v["dataProvider"] in providers and v["dataConsumer"] == contract["consumer"]["id"],
                    f"consent {who} is not genuine")
        report.test(v["purpose"] == contract["purpose"]["code"] and "federated" in allowed["uses"]
                    and set(c["fields"]) <= set(v["fields"]), f"consent {who} does not cover this training")
        report.test(allowed["validFrom"] <= c["at"] < allowed["expiresAt"] and not revoked(raw, v["statusIndex"]),
                    f"consent {who} was not live")
        report.test(allowed["maxUses"] is None, f"consent {who} has a limit on training steps")
        report.test(v["principal"]["adult"] or contract["children"]["allowed"], f"consent {who} is from a child")
    return report


def check_passport(b, trust=None, now=None, file=None):
    """Does this passport hold today, and is it for this model file (bytes)?"""
    report = Report()
    contract, s, now = b["contract"], b["statement"], time.time() if now is None else now
    chash = check_contract(contract, b["keys"], trust, report)
    ours = s["type"] == "ReleasePassport"
    report.as_of = s["at"]
    report.section("The independent auditor signed this passport" if ours else
                   "The model builder signed this passport. Nobody here saw this model being trained")
    report.test(s["type"] in ("ReleasePassport", "OutsidePassport") and s["contract"] == chash
                and signed_by(contract["auditor" if ours else "consumer"]["key"], s), "the passport does not hold")
    report.section("It is still valid")
    report.test(s["at"] - contract["consent"]["clockSkewSeconds"] <= now, "it was signed in the future")
    report.test(now < s["until"], f"it ended {(now - s['until']) / DAY:.0f} days ago. Ask for a new one")
    if ours:
        report.section("The release is within the contract")
        report.test(s["epsilon"] <= contract["privacy"]["epsilonCap"], "the privacy limit was passed")
        report.test(s["approved"] or not contract.get("release", {}).get("approval"), "the contract asks for an approval, and there is none")
        want = b["builder"]
        report.test(signed_by(contract["consumer"]["key"], want) and want["type"] == "PassportFile" and want["statement"] == digest(s),
                    "the model builder did not sign which file this is for")
        want = want["file"]
    else:
        want = s["file"]
    if file is None:
        report.unlinked = True
        return report
    report.section("It belongs to this model file")
    if report.test(sha(file) == want, "this is another model file") and ours:
        weights = json.loads(file)["weights"]
        report.test({k: weights_hash(w) for k, w in weights.items()} == s["models"], "the file holds other weights than the auditor checked")
    return report


def load(path):
    with open(path, "rb") as f:
        data = f.read(MAX_BYTES)
    if data[:2] == b"\x1f\x8b":
        import io
        data = gzip.GzipFile(fileobj=io.BytesIO(data)).read(MAX_BYTES)
    return json.loads(data)


def check(bundle, trust=None, max_age=None, now=None, file=None):
    """`max_age` in days refuses older evidence: people may have withdrawn since."""
    report = _check(bundle, trust, now, file)
    if max_age is not None:
        report.section(f"The evidence is not older than {max_age:g} days")
        age = (time.time() if now is None else now) - (report.as_of or 0)
        report.test(-DAY < age <= max_age * DAY, f"it is {age / DAY:.0f} days old. Ask for a new file")
    return report


def _check(bundle, trust, now=None, file=None):
    try:
        if bundle.get("format") == "consenttrace-person/4":
            return check_person(bundle, trust)
        if bundle.get("format") == "consenttrace-audit/3":
            return check_audit(bundle, trust)
        if bundle.get("format") == "consenttrace-passport/1":
            return check_passport(bundle, trust, now, file)
        if bundle.get("format") == "consenttrace-clearance/1":
            return check_clearance(bundle, trust)
        problem = "unknown file format"
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, struct.error) as error:
        problem = f"malformed evidence: {type(error).__name__} {error}"
    report = Report()
    report.section("File is well formed")
    report.test(False, problem)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check a ConsentTrace evidence file.")
    parser.add_argument("file")
    parser.add_argument("--answer", help="also check one signed answer of the model")
    parser.add_argument("--trust", help="keys you obtained separately from the evidence")
    parser.add_argument("--max-age", type=float, metavar="DAYS", help="refuse evidence older than this")
    parser.add_argument("--model", metavar="FILE", help="for a passport: the model file it should belong to")
    args = parser.parse_args(argv)
    evidence, trust = load(args.file), load(args.trust) if args.trust else None
    report = check_answer(load(args.answer), evidence, trust) if args.answer else check(evidence, trust, args.max_age, file=Path(args.model).read_bytes() if args.model else None)
    if not args.trust:
        print("WARNING: no --trust file. This only shows the evidence agrees with itself.\n")
    for c in report.checks:
        print(f"{'FAIL' if c['problems'] else 'ok  '}  {c['check']} ({c['count']} checks)")
        for problem in c["problems"][:5]:
            print(f"        {problem}")
        if len(c["problems"]) > 5:
            print(f"        and {len(c['problems']) - 5} more")
    if hasattr(report, "unlinked"):
        print("\nWARNING: no --model file. This does not say which model the passport is for.")
    if hasattr(report, "traced") and hasattr(report, "epsilon"):
        print(f"\n{report.batches} batches, {report.traced} uses of a record traced to a consent, "
              f"epsilon {report.epsilon:.2f} for model users, "
              f"{report.auditor_epsilon:.2f} for a reader of these receipts")
        print(f"Model parts in use: {', '.join(map(str, report.served)) or 'none'}")
    if report.as_of:
        print(f"\nThis shows the state on {time.strftime('%d-%m-%Y %H:%M', time.gmtime(report.as_of))} UTC, "
              f"{max(0, time.time() - report.as_of) / DAY:.0f} days ago. Withdrawals after that are not in it.")
    print("Not checked, because no file can show it:")
    for line in NOT_CHECKED:
        print(f"  - {line}")
    print("\nRESULT:", "PASS" if report.ok else "FAIL")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
