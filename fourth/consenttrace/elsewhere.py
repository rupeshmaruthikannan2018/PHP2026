"""Models trained in other tools: check their data first, then watch them for withdrawals.

The training itself stays outside, so nobody redoes it here. What this proves is narrower than for
our own model: which people the signed clearance covered, and that each consent was live then.
"""

import csv
import io
import re
import secrets

from .bundle import contract_hash, trust_file
from .consent import is_revoked, refusal
from .crypto import digest
from .project import ProjectError, need, read_table

DAY = 86400
MOST = 200_000  # people in one check
UNUSED_DAYS = 7  # a clearance no model was registered for is forgotten after this
WHY = {
    "withdrawn": "the consent was withdrawn", "ended": "the consent has ended", "unknown": "nobody here has this number",
    "refused": "there was no usable consent when the record came in", "twice": "the person is in the file more than once",
    "limit": "the person limited the number of training steps, which another tool cannot keep"}


def unusable(consent, contract, bits, now):
    """Why this consent does not cover training in another tool, or None."""
    why = refusal(consent, contract, consent["dataProvider"], now)
    return ("withdrawn" if is_revoked(bits, consent["statusIndex"]) else "ended" if why == "expired" else
            "refused" if why else "limit" if consent["permission"]["maxUses"] else None)


HELD = "this project was restored from a backup, so first confirm that later withdrawals are in it"


class Elsewhere:
    def __init__(self, run):
        self.run, self.store = run, run.desk.store

    # --- Before training

    def clear(self, people, provider=None, fields=()):
        """Which of these people may be used right now. `people` are consent IDs, or numbers of `provider`."""
        run, asked = self.run, [str(p).strip() for p in people]
        need(not run.held, HELD)
        need(0 < len(asked) <= MOST, f"please send between 1 and {MOST:,} people")
        need(provider in (None, "", *run.spec["providers"]), f"{provider} is not an organisation in this project")
        numbers = run.numbers(provider) if provider else {}
        ids = [numbers.get(p.lower(), (p, True)) for p in asked]
        head, bits = run.fresh_list()
        newest = {}  # any version of a consent leads to the person's current one
        for c in run.manager.versions(list({c for c, _ in ids})).values():
            newest[c["principal"]["ref"]] = c
            newest[c["consentId"]] = c["principal"]["ref"]
        contract, now = run.coordinator.contract, run.clock()
        keep, lines, seen, covered = [], [], set(), {}
        for i, (consent_id, let_in) in enumerate(ids):
            person = newest.get(consent_id)
            consent = newest[person] if person else None
            why = ("unknown" if consent is None else "refused" if not let_in else unusable(consent, contract, bits, now)
                   or ("twice" if person in seen else None))
            seen.add(person)
            if why:
                lines.append([i, why])
            else:
                keep.append(i)
                covered[person] = consent["consentId"]
        counts = {}
        for _, why in lines:
            counts[why] = counts.get(why, 0) + 1
        consents, (fields, uncovered) = sorted(covered.values()), self.covered_fields(fields)
        clearance = run.coordinator.signer.sign({
            "type": "Clearance", "id": secrets.token_hex(8), "contract": contract_hash(contract),
            "purpose": contract["purpose"]["text"], "at": now, "headSeq": head["seq"], "listHash": head["listHash"],
            "people": len(consents), "consents": digest(consents), "fields": sorted(fields)})
        self._forget_unused(now)
        self.store.put("clearance", clearance["id"], {"clearance": clearance, "consents": consents,
                                                      "asked": len(asked), "head": head})
        return {"clearance": clearance, "keep": keep, "left": lines, "why": counts, "asked": len(asked),
                "notCovered": uncovered}

    def covered_fields(self, names):
        """(our names of the fields the consent covers, the ones it does not cover)."""
        contract, columns = self.run.coordinator.contract, self.run.spec.get("columns", {})
        ours = [f["name"] for f in [*contract["features"], contract["label"]]]
        theirs = {**{n: n for n in ours}, **{columns[n]: n for n in ours if n in columns}}
        return [theirs[n] for n in names if n in theirs], [n for n in names if n not in theirs]

    def _forget_unused(self, now):
        used = {m["clearance"] for m in self.store.all("othermodel").values()}
        for key, saved in self.store.all("clearance").items():
            if key not in used and now - saved["clearance"]["at"] > UNUSED_DAYS * DAY:
                self.store.delete("clearance", key)

    def clear_file(self, file, provider=None):
        """Check a CSV file. Also returns it without the people and columns no consent covers."""
        names, rows = read_table(file)
        need(rows, "there are no rows in this file")
        own = self.run.spec.get("columns", {}).get("person_id", "person_id")
        number = next((n for n in names if n == "consent_id"), None) or next(
            (n for n in names if n == own or re.sub(r"[^a-z]", "", n.lower()) == "personid"), None)
        need(number, f"the file needs a column {own} with your numbers for the people, or consent_id")
        need(number == "consent_id" or provider, "please say whose numbers these are")
        fields = [n for n in names if n != number]
        out = self.clear([r[number] or "?" for r in rows], None if number == "consent_id" else provider, fields)
        kept = [number, *(n for n in fields if n not in out["notCovered"])]
        clean = io.StringIO(newline="")
        table = csv.DictWriter(clean, kept, extrasaction="ignore")
        table.writeheader()
        table.writerows(rows[i] for i in out["keep"])
        return {**out, "clean": clean.getvalue(), "left": [[i + 2, WHY[why]] for i, why in out["left"][:50]]}

    def example(self):
        """A made-up training file for this project: people who agreed, some who left, and some nobody knows."""
        run, gone = self.run, self.run.manager.withdrawn_ids()[:10]
        live = [c for p in run.providers for c in p.consent_ids()[:100]]
        name = run.coordinator.contract["features"][0]["name"]
        rows = [*dict.fromkeys([*live, *gone]), *(f"unknown-{i}" for i in range(1, 6))]
        return "\n".join([f"consent_id,{name},home_address", *(f"{c},,Street {i}" for i, c in enumerate(rows, 1))]) + "\n"

    # --- After training

    def register(self, name, clearance_id, whole=False, file_hash="", by="The operator"):
        """Watch a model. `whole` means it was trained on everybody in the file, not on the cleared people only."""
        name, file_hash, saved = str(name).strip()[:80], str(file_hash).strip().lower(), self.store.get("clearance", str(clearance_id))
        need(name, "please give the model a name")
        need(saved, "please check the training data again")
        need(not file_hash or re.fullmatch(r"[0-9a-f]{64}", file_hash), "the model's fingerprint must be a SHA-256 hash")
        need(whole or saved["consents"], "nobody in this file may be used, so there is nothing to train on")
        now = self.run.clock()
        old = next((m for m in self.store.all("othermodel").values() if m["name"].lower() == name.lower() and not m["retiredAt"]), None)
        entry = {"id": secrets.token_hex(6), "name": name, "at": now, "by": by, "clearance": saved["clearance"]["id"],
                 "whole": whole is True, "file": file_hash, "retiredAt": None}
        with self.store.together():
            if old:  # trained again, so the earlier one is out of use
                self.store.put("othermodel", old["id"], {**old, "retiredAt": now})
            self.store.put("othermodel", entry["id"], entry)
        return self.status(entry)

    def retire(self, model_id):
        entry = self.store.get("othermodel", model_id)
        need(entry and not entry["retiredAt"], "there is no such model in use")
        self.store.put("othermodel", model_id, {**entry, "retiredAt": self.run.clock()})
        return {}

    def status(self, entry, withdrawn=None):
        """May this model stay in use? A withdrawal after training calls for a new one."""
        saved, run = self.store.get("clearance", entry["clearance"]), self.run
        withdrawn = run.manager.withdrawn_ids() if withdrawn is None else withdrawn
        gone = set(saved["consents"]) & set(withdrawn)
        first = min((run.manager.revoked_at(c) for c in gone), default=None)
        without = saved["asked"] - saved["clearance"]["people"] if entry["whole"] else 0
        due = first and max(first, entry["at"]) + run.choice("rebuildWithinDays") * DAY
        return {**entry, "people": saved["asked"] if entry["whole"] else saved["clearance"]["people"], "without": without,
                "gone": len(gone), "due": due, "late": bool(due) and run.clock() > due,
                "held": bool(run.held), "current": not run.held and not entry["retiredAt"] and not gone and not without}

    def listing(self):
        models = sorted(self.store.all("othermodel").values(), key=lambda m: (m["retiredAt"] is not None, -m["at"]))
        withdrawn = self.run.manager.withdrawn_ids() if models else []
        return [self.status(m, withdrawn) for m in models]

    def named(self, name):
        found = next((m for m in self.store.all("othermodel").values() if m["name"].lower() == name.lower() and not m["retiredAt"]), None)
        if found is None:
            raise ProjectError("there is no such model in use")
        return self.status(found)

    def passport(self, name, days=7):
        """Like our own model's passport, but it says less: nobody here saw the training."""
        need(type(days) is int and 1 <= days <= 30, "a passport can be valid for 1 to 30 days")
        state, run = self.named(name), self.run
        need(not state["held"], HELD)
        need(state["current"], "this model must be trained again first")
        need(state["file"], "register the model with its file first, so that the passport fits one file only")
        co, (head, _), now = run.coordinator, run.fresh_list(), run.clock()
        statement = co.signer.sign({
            "type": "OutsidePassport", "contract": contract_hash(co.contract), "name": state["name"], "at": now, "until": now + days * DAY,
            "registeredAt": state["at"], "clearance": state["clearance"], "peopleAtLeast": state["people"] // 50 * 50,
            "headSeq": head["seq"], "listHash": head["listHash"], "file": state["file"]})
        return {"format": "consenttrace-passport/1", "keys": trust_file(run), "contract": co.contract, "statement": statement}

    def evidence(self, clearance_id):
        """A file anyone can check with verify.py: the clearance and every consent it stands on."""
        saved = self.store.get("clearance", clearance_id)
        need(saved, "there is no such clearance")
        manager = self.run.manager
        return {"format": "consenttrace-clearance/1", "keys": trust_file(self.run), "contract": self.run.coordinator.contract,
                "clearance": saved["clearance"],
                "head": saved["head"], "list": manager.snapshots()[saved["head"]["listHash"]],
                "consents": list(manager.artefacts(saved["consents"]).values())}
