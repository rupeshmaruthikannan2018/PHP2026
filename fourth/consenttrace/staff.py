"""Links for the people who work here. Each opens only what that job needs, and carries their name.

The link printed at start is the operator's and opens everything.
"""

import secrets

from .crypto import sha

ROLES = {
    "support": {
        "title": "Helps people with their consent",
        "GET": {"/api/state", "/api/consents", "/api/person", "/api/standard", "/api/notice", "/api/duties"},
        "POST": {"/api/link", "/api/enrol", "/api/renew", "/api/request", "/api/removal", "/api/answer"}},
    "reviewer": {
        "title": "Checks the evidence and the rules",
        "GET": {"/api/state", "/api/batch", "/api/rules", "/api/export", "/api/models", "/api/clearance"},
        "POST": {"/api/check", "/api/drill", "/api/attack"}},
}


class StaffError(Exception):
    pass


class Staff:
    def __init__(self, store, clock):
        self.store = store
        self.clock = clock

    def add(self, name, role):
        name = name.strip()[:80]
        if not name or role not in ROLES:
            raise StaffError("please give a name and choose a job")
        if any(s["name"].lower() == name.lower() for s in self.listing()):
            raise StaffError(f"{name} already has a link. Remove it first")
        secret, staff_id = "st-" + secrets.token_urlsafe(24), secrets.token_hex(6)
        self.store.put("staff", staff_id, {"id": staff_id, "name": name, "role": role, "since": self.clock(),
                                           "key": sha(secret.encode())})  # only its hash is kept
        return {"token": secret, "name": name}

    def remove(self, staff_id):
        if self.store.get("staff", staff_id) is None:
            raise StaffError("there is no such person")
        self.store.delete("staff", staff_id)

    def owner(self, secret):
        key = sha(secret.encode())
        return next((s for s in self.store.all("staff").values() if s["key"] == key), None)

    def listing(self):
        return [{k: s[k] for k in ("id", "name", "role", "since")} for s in self.store.all("staff").values()]
