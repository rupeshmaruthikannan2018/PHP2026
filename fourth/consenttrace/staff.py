"""Links for the people who work here. Each opens only what that job needs, and carries their name.

The link printed at start is the operator's and opens everything.
"""

import base64
import hmac
import secrets
import struct
from urllib.parse import quote

from .crypto import sha

DAY = 86400
LASTS = (7, 30, 90, 365)  # days a link can last
SITTING = 12 * 3600  # seconds until the second step is asked again
TRIES, WAIT = 5, 900  # wrong codes in a row, and the seconds to wait after that

ROLES = {
    "support": {
        "title": "Helps people with their consent",
        "GET": {"/api/state", "/api/consents", "/api/person", "/api/receipt", "/api/standard", "/api/notice", "/api/duties"},
        "POST": {"/api/link", "/api/enrol", "/api/renew", "/api/request", "/api/removal", "/api/answer"}},
    "reviewer": {
        "title": "Checks the evidence and the rules",
        "GET": {"/api/state", "/api/batch", "/api/rules", "/api/export", "/api/models", "/api/clearance", "/api/policy", "/api/passport", "/api/privacy"},
        "POST": {"/api/check", "/api/drill", "/api/attack", "/api/policy-approve", "/api/release-approve"}},
}


class StaffError(Exception):
    pass


class Staff:
    def __init__(self, store, clock):
        self.store = store
        self.clock = clock
        self.sittings, self.wrong = {}, {}

    def add(self, name, role, days=90, second=False):
        """`second` also asks for a code from an authenticator app, as in RFC 6238."""
        name = name.strip()[:80]
        if not name or role not in ROLES:
            raise StaffError("please give a name and choose a job")
        if days not in LASTS:
            raise StaffError("please choose how long the link lasts")
        if any(s["name"].lower() == name.lower() for s in self.listing()):
            raise StaffError(f"{name} already has a link. Remove it first")
        secret, staff_id = "st-" + secrets.token_urlsafe(24), secrets.token_hex(6)
        code = base64.b32encode(secrets.token_bytes(20)).decode() if second else None
        self.store.put("staff", staff_id, {"id": staff_id, "name": name, "role": role, "since": self.clock(),
                                           "until": self.clock() + days * DAY, "second": code,
                                           "key": sha(secret.encode())})  # only its hash is kept
        out = {"token": secret, "name": name}
        if code:
            out |= {"second": code, "app": f"otpauth://totp/ConsentTrace:{quote(name)}?secret={code}&issuer=ConsentTrace"}
        return out

    def _until(self, person):
        return person.get("until", person["since"] + 365 * DAY)  # links made before they had an end

    def remove(self, staff_id):
        if self.store.get("staff", staff_id) is None:
            raise StaffError("there is no such person")
        self.store.delete("staff", staff_id)

    def owner(self, secret):
        key = sha(secret.encode())
        return next((s for s in self.store.all("staff").values() if s["key"] == key and self.clock() < self._until(s)), None)

    # --- The second step

    def needs_code(self, person, sitting):
        """`sitting` is what enter() gave. It is kept in memory only, so a restart asks again."""
        if not person.get("second"):
            return False
        owner, until = self.sittings.get(sha(sitting.encode()), (None, 0))
        return owner != person["id"] or self.clock() >= until

    def enter(self, person, code):
        now = self.clock()
        wrong, last = self.wrong.get(person["id"], (0, 0))
        if wrong >= TRIES and now < last + WAIT:
            raise StaffError(f"too many wrong codes. Try again in {int((last + WAIT - now) // 60) + 1} minutes")
        if wrong >= TRIES:
            wrong = 0
        step = int(now // 30)
        used = self.store.get("staffStep", person["id"], 0)  # a code counts once
        hit = next((s for s in (step, step - 1, step + 1) if s > used
                    and hmac.compare_digest(totp(person["second"], s).encode(), code.replace(" ", "").encode())), None)
        if hit is None:
            self.wrong[person["id"]] = (wrong + 1, now)
            raise StaffError("that code is not right. Codes change every 30 seconds")
        self.wrong.pop(person["id"], None)
        self.store.put("staffStep", person["id"], hit)
        sitting = secrets.token_urlsafe(24)
        self.sittings = {k: v for k, v in self.sittings.items() if v[1] > now} | {sha(sitting.encode()): (person["id"], now + SITTING)}
        return {"sitting": sitting}

    def listing(self):
        return [{**{k: s[k] for k in ("id", "name", "role", "since")}, "until": self._until(s), "over": self.clock() >= self._until(s),
                 "second": bool(s.get("second"))} for s in self.store.all("staff").values()]


def totp(secret, step):
    """The six digits an authenticator app shows in this half minute."""
    mark = hmac.new(base64.b32decode(secret), struct.pack(">Q", step), "sha1").digest()
    at = mark[-1] & 15
    return f"{(struct.unpack('>I', mark[at:at + 4])[0] & 0x7fffffff) % 10**6:06d}"
