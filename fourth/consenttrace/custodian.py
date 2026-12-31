"""The retention officer: the only one who can open sealed copies, and every opening is logged.

Rule 8(3) requires data to be kept for a year for the purposes in the Seventh Schedule, even
after an account is deleted. This keeps it from being used for anything else.
"""

import json

from .crypto import MaskKey, unseal


class Custodian:
    def __init__(self, store, clock):
        self.store = store
        self.clock = clock
        key = store.get("meta", "key")
        if key is None:
            key = MaskKey().private_bytes.hex()
            store.put("meta", "key", key)
        self._key = MaskKey(bytes.fromhex(key))

    @property
    def public(self):
        return self._key.public

    def open(self, provider, unit, authority, reason):
        """Open one sealed copy for a lawful written demand."""
        if not authority.strip() or not reason.strip():
            raise ValueError("an opening needs the authority and the reason")
        held = provider.sealed_copy(unit)
        if held is None:
            return None
        self.store.put("opening", str(len(self.store.all("opening"))), {
            "at": self.clock(), "provider": provider.name, "consentId": held["consentId"],
            "authority": authority, "reason": reason})
        return json.loads(unseal(
            self._key.private_bytes, self.public, held["sealed"], [provider.name, unit]))

    def openings(self):
        return list(self.store.all("opening").values())
