"""Other programs that hold copies or act on a consent, such as a hospital's own software.

Each gets one key. With it a program can ask whether a consent is live, and is told when one is
withdrawn, changed or over. Messages carry consent IDs, never a name or a record.
"""

import hashlib
import hmac
import http.client
import json
import secrets
import ssl
from urllib.parse import urlsplit

from .crypto import sha

LOOPBACK = ("127.0.0.1", "localhost", "::1")
KEEP_DAYS = 365
FAILED_AFTER = 3  # days without a confirmation
OVERLAP = 86400  # seconds an old key still works after it was replaced
KINDS = ("withdrawn", "changed", "ended", "ending", "answered", "breach")


class SystemsError(Exception):
    pass


class Systems:
    def __init__(self, store, clock):
        self.store = store
        self.clock = clock

    def add(self, name, url="", answers=False, trains=False):
        name, url = name.strip()[:80], url.strip()
        if not name:
            raise SystemsError("please give the system a name")
        if url:
            try:
                parts = urlsplit(url)
                fine = parts.hostname and parts.port != 0 and not parts.username and (
                    parts.scheme == "https" or parts.scheme == "http" and parts.hostname in LOOPBACK)
            except ValueError:
                fine = False
            if not fine:
                raise SystemsError("the address must start with https://")
        secret, system_id = "sys-" + secrets.token_urlsafe(24), secrets.token_hex(6)
        # The key itself is kept, because it also signs the messages we send.
        self.store.put("system", system_id, {"id": system_id, "name": name, "url": url, "key": secret, "answers": answers,
                                             "trains": trains,
                                             "since": self.clock()})
        return {"id": system_id, "key": secret}

    def remove(self, system_id):
        if self.store.get("system", system_id) is None:
            raise SystemsError("there is no such system")
        self.store.delete("system", system_id)
        for event in self._events(system_id):
            self.store.delete("event", event["id"])

    def new_key(self, system_id):
        """Replace a key. The old one works for one more day, so nothing stops while it is changed."""
        system = self.store.get("system", system_id)
        if system is None:
            raise SystemsError("there is no such system")
        secret = "sys-" + secrets.token_urlsafe(24)
        self.store.put("system", system_id, {**system, "key": secret, "keySince": self.clock(),
                                             "old": sha(system["key"].encode()), "oldUntil": self.clock() + OVERLAP})
        return {"id": system_id, "key": secret}

    def owner(self, key):
        """Which system this key belongs to. Compared by hash, so timing tells nothing."""
        given, now = sha(key.encode()), self.clock()
        return next((s["id"] for s in self.store.all("system").values()
                     if sha(s["key"].encode()) == given or s.get("old") == given and now < s["oldUntil"]), None)

    def may(self, system_id, what):
        """`what` is answers (ask our model) or trains (check training data for its own models)."""
        return bool((self.store.get("system", system_id) or {}).get(what))

    def _events(self, system_id=None, waiting=False):
        return [e for e in self.store.all("event").values()
                if system_id in (None, e["system"]) and not (waiting and e["confirmedAt"])]

    def tell(self, kind, consent_ids, only=None):
        """Queue one message per system and consent. `only` is one system."""
        if kind not in KINDS:
            raise ValueError(kind)
        now, events = self.clock(), []
        for system in self.store.all("system").values():
            if only not in (None, system["id"]):
                continue
            for consent_id in consent_ids:
                event_id = secrets.token_hex(8)
                events.append((event_id, {
                    "id": event_id, "system": system["id"], "kind": kind, "consentId": consent_id,
                    "at": now, "confirmedAt": None, "tries": 0}))
        if events:
            self.store.put_many("event", events)

    def waiting(self, system_id):
        """What this system has not confirmed yet, oldest first."""
        return [self._public(e) for e in self._events(system_id, True)[:200]]

    @staticmethod
    def _public(event):
        return {k: event[k] for k in ("id", "kind", "consentId", "at")}

    def confirm(self, system_id, event_ids, stopped=False):
        """The system has these messages. `stopped` says it also stopped using the data."""
        done = []
        for event_id in event_ids:
            event = self.store.get("event", event_id)
            if event and event["system"] == system_id and (not event["confirmedAt"] or stopped and not event.get("stoppedAt")):
                now = self.clock()
                done.append((event_id, {**event, "confirmedAt": event["confirmedAt"] or now, **({"stoppedAt": now} if stopped else {})}))
        if done:
            self.store.put_many("event", done)
        return len(done)

    def missed(self, system_id, event_ids):
        """Sending these did not work."""
        self.store.put_many("event", [(e["id"], {**e, "tries": e["tries"] + 1}) for e in self._events(system_id, True)
                                      if e["id"] in set(event_ids)])

    def about(self, consent_ids):
        """What each system did with the withdrawal of this person."""
        names, out, mine = {s["id"]: s["name"] for s in self.store.all("system").values()}, {}, set(consent_ids)
        for e in self._events():
            if e["kind"] == "withdrawn" and e["consentId"] in mine:
                state = "stopped" if e.get("stoppedAt") else "told" if e["confirmedAt"] else "failed" if self._late(e) else "waiting"
                order = ("failed", "waiting", "told", "stopped")  # the least finished of its messages counts
                out[e["system"]] = min(out.get(e["system"], state), state, key=order.index)
        return [{"name": names[s], "state": state} for s, state in out.items()]

    def _late(self, event):
        return not event["confirmedAt"] and self.clock() - event["at"] > FAILED_AFTER * 86400

    def listing(self):
        out = []
        for s in self.store.all("system").values():
            events = self._events(s["id"])
            open_ones = [e for e in events if not e["confirmedAt"]]
            out.append({"id": s["id"], "name": s["name"], "url": s["url"], "answers": bool(s.get("answers")), "trains": bool(s.get("trains")), "told": len(events), "keySince": s.get("keySince", s["since"]),
                        "waiting": len(open_ones), "tries": max((e["tries"] for e in open_ones), default=0),
                        "failed": any(map(self._late, open_ones)), "since": min((e["at"] for e in open_ones), default=None)})
        return out

    def outbox(self):
        """[(system, messages)] for systems that have an address."""
        found = []
        for s in self.store.all("system").values():
            events = self._events(s["id"], True)[:200] if s["url"] else []
            if events:
                found.append((s, [self._public(e) for e in events]))
        return found

    def tidy(self, days=KEEP_DAYS):
        """Forget confirmed messages after that many days."""
        for e in self._events():
            if e["confirmedAt"] and self.clock() - e["confirmedAt"] > days * 86400:
                self.store.delete("event", e["id"])


def send(system, messages, timeout=5):
    """POST the messages. True if the system took them. Redirects are not followed."""
    body = json.dumps({"events": messages}).encode()
    parts = urlsplit(system["url"])
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    extra = {"context": ssl.create_default_context()} if parts.scheme == "https" else {}
    link = kind(parts.hostname, parts.port, timeout=timeout, **extra)
    try:
        link.request("POST", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""), body, {
            "Content-Type": "application/json",
            "X-Signature": hmac.new(system["key"].encode(), body, hashlib.sha256).hexdigest()})
        return 200 <= link.getresponse().status < 300
    except (OSError, http.client.HTTPException, ValueError):
        return False
    finally:
        link.close()
