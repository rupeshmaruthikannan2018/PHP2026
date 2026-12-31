"""Requests from people, and what to do after a data breach.

Rights: sections 11 to 14 of the Act and rule 14. Breach: section 8(6), rule 7, and
CERT-In's directions of 28 April 2022.
"""

import secrets

from .crypto import sha

DAY, HOUR = 86400, 3600
KINDS = ("access", "correction", "erasure", "grievance", "nomination")


class RightsError(Exception):
    pass

# A request still open after this share of its time goes to the Data Protection Officer.
ESCALATE_AFTER = 2 / 3
MAX_OPEN = 20  # per person, so one link cannot fill the desk
LATER = ("cause", "who", "prevention")


class RightsDesk:
    def __init__(self, store, clock):
        self.store = store
        self.clock = clock

    # --- A person's own link

    def make_link(self, consent_id):
        """A new secret for one person's own page. The one before it stops working."""
        for old, owner in self.store.all("link").items():
            if owner == consent_id:
                self.store.delete("link", old)
        secret = "me-" + secrets.token_urlsafe(24)
        self.store.put("link", sha(secret.encode()), consent_id)  # only its hash is kept
        return secret

    def linked(self):
        """Consents that have a link."""
        return set(self.store.all("link").values())

    def make_links(self, consent_ids):
        """Like make_link, for many people at once: {consent ID: secret}."""
        made = {c: "me-" + secrets.token_urlsafe(24) for c in consent_ids}
        with self.store.together():
            for old, owner in self.store.all("link").items():
                if owner in made:
                    self.store.delete("link", old)
            self.store.put_many("link", [(sha(s.encode()), c) for c, s in made.items()])
        return made

    def owner_of(self, secret):
        return self.store.get("link", sha(secret.encode()))

    # --- Requests

    def open(self, kind, consent_id, text, within_days, answer=None):
        if kind not in KINDS:
            raise RightsError("unknown kind of request")
        if kind in ("grievance", "nomination") and not text.strip():
            raise RightsError("please write a few words")
        if sum(not r["answeredAt"] for r in self.requests(consent_id)) >= MAX_OPEN:
            raise RightsError("there are already many open requests, so please wait for an answer")
        now = self.clock()
        request = {"id": secrets.token_hex(6), "kind": kind, "consentId": consent_id,
                   "text": text.strip()[:2000], "at": now, "due": now + within_days * DAY,
                   "answer": answer, "answeredAt": now if answer else None}
        self.store.put("request", request["id"], request)
        return request

    def answer(self, request_id, text):
        request = self.store.get("request", request_id)
        if request is None or request["answeredAt"] or not text.strip():
            raise RightsError("there is no such open request")
        request.update(answer=text.strip()[:2000], answeredAt=self.clock())
        self.store.put("request", request_id, request)
        return request

    # --- Who looked at or changed what (rule 6 asks for access logs, kept for a year)

    def note_visit(self, who, what, consent_id=None):
        now = self.clock()
        self.store.put("visit", f"{now:.3f}-{secrets.token_hex(4)}",
                       {"at": now, "who": who, "what": what, "consentId": consent_id})

    def visits(self, consent_id=None):
        """Newest first."""
        found = [v for v in self.store.all("visit").values() if consent_id in (None, v["consentId"])]
        return found[::-1]

    def forget_visits(self, days=365):
        """Remove entries older than that."""
        for key, v in self.store.all("visit").items():
            if self.clock() - v["at"] > days * DAY:
                self.store.delete("visit", key)

    def requests(self, consent_id=None):
        found = [r for r in self.store.all("request").values()
                 if consent_id in (None, r["consentId"])]
        now = self.clock()
        return sorted(({**r, "late": not r["answeredAt"] and now > r["due"],
                        "escalated": not r["answeredAt"]
                        and now > r["at"] + ESCALATE_AFTER * (r["due"] - r["at"])} for r in found),
                      key=lambda r: (r["answeredAt"] is not None, r["due"]))

    # --- Breach

    def report_breach(self, provider, facts, consent_ids, contact):
        """Record a breach and draft every notice the law asks for. It sends nothing."""
        for name in ("nature", "extent", "place", "consequences", "measures", "advice"):
            if not str(facts.get(name, "")).strip():
                raise RightsError(f"please fill in: {name}")
        now = self.clock()
        breach = {
            "id": secrets.token_hex(6), "provider": provider, "awareAt": now,
            "facts": {k: str(v)[:2000] for k, v in facts.items()}, "affected": consent_ids,
            "contact": contact,
            "duties": {
                "people": {"to": "Each affected person", "rule": "Rule 7(1)", "due": now,
                           "within": "without delay", "doneAt": None},
                "board": {"to": "Data Protection Board, first notice", "rule": "Rule 7(2)(a)",
                          "due": now, "within": "without delay", "doneAt": None},
                "certin": {"to": "CERT-In", "rule": "CERT-In directions 2022",
                           "due": now + 6 * HOUR, "within": "6 hours", "doneAt": None},
                "boardFull": {"to": "Data Protection Board, full report", "rule": "Rule 7(2)(b)",
                              "due": now + 72 * HOUR, "within": "72 hours", "doneAt": None}}}
        self.store.put("breach", breach["id"], breach)
        return breach

    def complete(self, breach_id, facts):
        """Add what was learned later. The full report asks for it within 72 hours."""
        breach = self.store.get("breach", breach_id)
        if breach is None or breach["duties"]["boardFull"]["doneAt"]:
            raise RightsError("there is no such open report")
        breach["facts"].update({k: str(facts.get(k, ""))[:2000] for k in LATER})
        self.store.put("breach", breach_id, breach)

    def breaches(self):
        now, out = self.clock(), []
        for b in self.store.all("breach").values():
            late = [k for k, d in b["duties"].items() if not d["doneAt"] and now > d["due"] + HOUR]
            out.append({**b, "affected": len(b["affected"]), "late": late, "letters": letters(b)})
        return sorted(out, key=lambda b: -b["awareAt"])

    def breach_letters(self, consent_ids):
        """The notices for one person, once the organisation has released them."""
        mine = set(consent_ids)
        return [{"at": b["duties"]["people"]["doneAt"], "text": letters(b)["people"]}
                for b in self.store.all("breach").values()
                if b["duties"]["people"]["doneAt"] and mine & set(b["affected"])]

    def duty_done(self, breach_id, duty):
        breach = self.store.get("breach", breach_id)
        if breach is None or duty not in breach["duties"]:
            raise RightsError("there is no such notice")
        if breach["duties"][duty]["doneAt"]:
            return []
        breach["duties"][duty]["doneAt"] = self.clock()
        self.store.put("breach", breach_id, breach)
        return breach["affected"]


def letters(b):
    f = b["facts"]
    blank = "[to be completed]"
    told = f"All {len(b['affected'])}" if b["duties"]["people"]["doneAt"] else blank
    return {
        "people": f"There was a data breach at {b['provider']} that involves your data.\n\n"
                  f"What happened: {f['nature']}\nHow much: {f['extent']}\n"
                  f"What it could mean for you: {f['consequences']}\n"
                  f"What we are doing: {f['measures']}\nWhat you can do: {f['advice']}\n\n"
                  f"Questions: {b['contact']}",
        "board": f"First notice of a personal data breach under rule 7(2)(a).\n\n"
                 f"Nature: {f['nature']}\nExtent: {f['extent']}, {len(b['affected'])} people\n"
                 f"Place: {f['place']}\nLikely impact: {f['consequences']}",
        "certin": f"Cyber incident report.\n\nAffected organisation: {b['provider']}\n"
                  f"Incident: {f['nature']}\nExtent: {f['extent']}\nPlace: {f['place']}\n"
                  f"Contact: {b['contact']}",
        "boardFull": f"Full report under rule 7(2)(b).\n\nUpdated description: {f['nature']}\n"
                     f"Events and reasons: {f.get('cause') or blank}\n"
                     f"Measures taken: {f['measures']}\nWho caused it: {f.get('who') or blank}\n"
                     f"Steps to prevent a repeat: {f.get('prevention') or blank}\n"
                     f"People told: {told}"}
