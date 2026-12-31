"""What each field is, and a second person's yes before a model is used.

The words here help people decide. They are not a legal classification: the DPDP Act has no list
of sensitive data, and other laws, such as those for health records, need a lawyer.
"""

from .crypto import digest

CLASSES = {
    "ordinary": "Ordinary",
    "health": "Health",
    "financial": "Money",
    "protected": "A group people must not be treated worse for",
    "identity": "Identifies a person",
}
SHORTEST_REASON = 10


class PolicyError(Exception):
    pass


class Policy:
    """The version is a hash of the content, so a yes can never move to other content."""

    def __init__(self, coordinator, desk, clock):
        self.coordinator, self.store, self.clock = coordinator, desk.store, clock

    def _content(self, given=None):
        c = self.coordinator.contract
        given = self.store.get("policy", "given", {}) if given is None else given
        return {
            "contract": c["id"], "purpose": c["purpose"]["text"], "basis": "consent, DPDP Act 2023, section 6",
            "place": c["dataLocation"], "consentDays": c["consent"].get("days"), "sealDays": c["retention"]["days"],
            "fields": [{"name": f["name"], "meaning": f.get("meaning") or f["name"],
                        "class": given.get(f["name"], {}).get("class"), "question": given.get(f["name"], {}).get("question", "")}
                       for f in [*c["features"], c["label"]]]}

    def current(self):
        content = self._content()
        version = digest(content)
        return {**content, "version": version, "approval": self.store.get("policyApproval", version),
                "classes": CLASSES, "open": self._open(content)}

    @staticmethod
    def _open(content):
        """What still stands in the way of a yes."""
        found = []
        for f in content["fields"]:
            if f["class"] is None:
                found.append(f"{f['meaning']}: not decided what it is")
            if f["class"] == "identity":
                found.append(f"{f['meaning']}: a model must not learn from what identifies a person")
            if f["question"]:
                found.append(f"{f['meaning']}: {f['question']}")
        return found

    def change(self, name, kind, question, by):
        names = {f["name"] for f in self._content()["fields"]}
        if name not in names or kind not in (None, *CLASSES):
            raise PolicyError("please choose a field and what it is")
        given = self.store.get("policy", "given", {})
        given[name] = {"class": kind, "question": question.strip()[:300]}
        self.store.put("policy", "given", given)
        self.store.put("policy", "lastChange", {"by": by, "at": self.clock()})
        return self.current()

    def approve(self, version, reason, who):
        """`who` is a colleague's {id, name}. The one who changed it last cannot approve it."""
        now = self.current()
        if version != now["version"]:
            raise PolicyError("this was changed after you opened it. Please read it again")
        if now["open"]:
            raise PolicyError("something is still open: " + now["open"][0])
        _check(reason, who, self.store.get("policy", "lastChange", {}).get("by"))
        self.store.put("policyApproval", version, {"by": who["name"], "id": who["id"], "at": self.clock(), "reason": reason.strip()[:500]})
        return self.current()

    # --- Releases

    def waiting(self):
        """The release that needs a yes before use: {index, hash, ...}, or None."""
        return self.coordinator.unapproved()

    def approve_release(self, release_hash, reason, who):
        """A yes for exactly this release under exactly these rules, written into the signed log."""
        waiting, rules = self.waiting(), self.current()
        if not waiting or waiting["hash"] != release_hash:
            raise PolicyError("this model is not waiting for approval any more. Please look again")
        if not rules["approval"]:
            raise PolicyError("first approve what each field is, on the Rules page")
        _check(reason, who, None)
        self.coordinator.approve(waiting["index"], rules["version"], who["id"])
        self.store.put("releaseApproval", release_hash, {"by": who["name"], "at": self.clock(), "reason": reason.strip()[:500]})
        return {}

    def approval_of(self, release):
        return self.store.get("releaseApproval", digest(release)) if release else None


def _check(reason, who, author):
    if not who:
        raise PolicyError("a colleague with a reviewer link has to approve this, not the operator")
    if who["name"] == author:
        raise PolicyError("the person who changed this last cannot approve it")
    if len(reason.strip()) < SHORTEST_REASON:
        raise PolicyError("please say in a few words what you checked")
