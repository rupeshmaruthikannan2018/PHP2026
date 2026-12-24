"""Hashing, signing, Merkle trees and keyed randomness used by every party."""

import base64
import functools
import hashlib
import hmac
import json
import math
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
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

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


@functools.lru_cache(maxsize=8)
def _discrete_table(sigma):
    reach = math.ceil(12 * sigma)
    mass = [math.exp(-k * k / (2 * sigma * sigma)) for k in range(-reach, reach + 1)]
    total, running, table = math.fsum(mass), 0, []
    for m in mass:
        running += int(m / total * 2**63)
        table.append(min(running, 2**63 - 1))
    return reach, np.array(table, dtype=np.uint64)


def discrete_gaussian(seed, n, sigma):
    """Whole-number Gaussian noise (Canonne, Kamath and Steinke 2020), drawn from a table.

    Sampling on integers avoids the known leaks of floating-point noise. The table is within
    about 1e-12 of the exact distribution, far below the contract's delta.
    """
    reach, table = _discrete_table(float(sigma))
    draws = np.searchsorted(table, uniform64(seed, n) >> np.uint64(1), side="right")
    return np.minimum(draws, 2 * reach).astype(np.int64) - reach


def lot(seed, name):
    """A 64-bit draw for one name, independent of who else is present."""
    return int.from_bytes(hashlib.blake2b(name.encode(), key=seed, digest_size=8).digest(), "big")


def seal(public, data, context):
    """Encrypt so that only the holder of the matching X25519 private key can read it."""
    once = X25519PrivateKey.generate()
    shared = once.exchange(X25519PublicKey.from_public_bytes(unb64(public)))
    # A new key each time, so a fixed nonce is never reused with the same key.
    box = AESGCM(prf(shared, "seal", public)).encrypt(b"\x00" * 12, data, canonical(context))
    return b64(once.public_key().public_bytes(*_RAW) + box)


def unseal(private_bytes, public, sealed, context):
    raw = unb64(sealed)
    key = X25519PrivateKey.from_private_bytes(private_bytes)
    shared = key.exchange(X25519PublicKey.from_public_bytes(raw[:32]))
    return AESGCM(prf(shared, "seal", public)).decrypt(b"\x00" * 12, raw[32:], canonical(context))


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
