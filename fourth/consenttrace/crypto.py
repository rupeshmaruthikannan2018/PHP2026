"""Hashing, signing, Merkle trees and keyed randomness used by every party."""

import base64
import hashlib
import hmac
import json
import os
import struct

import numpy as np
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms

DOMAIN = b"consenttrace/v1\x00"
_RAW = (serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def canonical(obj):
    """Canonical JSON bytes. Every signature and hash is taken over this form."""
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def digest(obj):
    return sha(DOMAIN + canonical(obj))


def b64(data):
    return base64.b64encode(data).decode()


def unb64(text):
    return base64.b64decode(text, validate=True)


class Signer:
    """An Ed25519 identity."""

    def __init__(self, private_bytes=None):
        raw = private_bytes or os.urandom(32)
        self._key = Ed25519PrivateKey.from_private_bytes(raw)
        self.private_bytes = raw
        self.public = b64(self._key.public_key().public_bytes(*_RAW))

    def sign(self, obj):
        """Return a copy of obj carrying a `sig` over everything else in it."""
        body = {k: v for k, v in obj.items() if k != "sig"}
        return {**body, "sig": b64(self._key.sign(DOMAIN + canonical(body)))}

    def sign_detached(self, obj):
        return b64(self._key.sign(DOMAIN + canonical(obj)))


def verify_detached(public, obj, sig):
    try:
        Ed25519PublicKey.from_public_bytes(unb64(public)).verify(
            unb64(sig), DOMAIN + canonical(obj)
        )
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def verify(public, obj):
    body = {k: v for k, v in obj.items() if k != "sig"}
    return verify_detached(public, body, obj.get("sig", ""))


# --- Merkle tree (RFC 6962 shape: leaves and nodes are hashed with different prefixes)


def leaf_hash(obj):
    return hashlib.sha256(b"\x00" + canonical(obj)).digest()


def _node(left, right):
    return hashlib.sha256(b"\x01" + left + right).digest()


def _split(n):
    k = 1
    while k * 2 < n:
        k *= 2
    return k


def merkle_root(hashes):
    if not hashes:
        return hashlib.sha256(b"").digest()
    if len(hashes) == 1:
        return hashes[0]
    k = _split(len(hashes))
    return _node(merkle_root(hashes[:k]), merkle_root(hashes[k:]))


def merkle_proof(hashes, index):
    """Sibling path from a leaf to the root, as [side, hex] pairs."""
    if len(hashes) <= 1:
        return []
    k = _split(len(hashes))
    if index < k:
        return merkle_proof(hashes[:k], index) + [["R", merkle_root(hashes[k:]).hex()]]
    return merkle_proof(hashes[k:], index - k) + [["L", merkle_root(hashes[:k]).hex()]]


def merkle_verify(leaf, proof, root_hex):
    node = leaf
    for side, sibling in proof:
        other = bytes.fromhex(sibling)
        node = _node(node, other) if side == "R" else _node(other, node)
    return hmac.compare_digest(node.hex(), root_hex)


# --- Keyed randomness


def prf(key, *parts):
    """32 pseudo-random bytes bound to the given context."""
    return hmac.new(key, DOMAIN + canonical(list(parts)), hashlib.sha256).digest()


def stream(seed, nbytes):
    cipher = Cipher(algorithms.ChaCha20(seed, b"\x00" * 16), mode=None)
    return cipher.encryptor().update(b"\x00" * nbytes)


def uniform64(seed, n):
    return np.frombuffer(stream(seed, 8 * n), dtype="<u8").copy()


def gaussian(seed, n, sd):
    """Box-Muller over a ChaCha20 stream, so a provider can recompute its own noise."""
    m = (n + 1) // 2
    raw = uniform64(seed, 2 * m) >> np.uint64(11)
    u = (raw.astype(np.float64) + 0.5) / 2.0**53
    radius = np.sqrt(-2.0 * np.log(u[:m]))
    angle = 2.0 * np.pi * u[m:]
    return sd * np.concatenate([radius * np.cos(angle), radius * np.sin(angle)])[:n]


class MaskKey:
    """X25519 key used to agree pairwise masks for secure aggregation."""

    def __init__(self, private_bytes=None):
        raw = private_bytes or os.urandom(32)
        self._key = X25519PrivateKey.from_private_bytes(raw)
        self.private_bytes = raw
        self.public = b64(self._key.public_key().public_bytes(*_RAW))

    def shared(self, other_public):
        secret = self._key.exchange(X25519PublicKey.from_public_bytes(unb64(other_public)))
        return prf(secret, "mask-key")


def pack_floats(values):
    return struct.pack(f"<{len(values)}d", *[float(v) for v in values])


def weights_hash(values):
    return sha(b"weights\x00" + pack_floats(values))
