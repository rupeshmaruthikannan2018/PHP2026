"""Portal credentials, encrypted on disk and released only to a driver that is signing in."""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import sys
from pathlib import Path
from urllib.parse import urlsplit

from .request import is_secret


def origin_of(url: str) -> str:
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ValueError("enter the portal address, starting with http:// or https://")
    port = f":{p.port}" if p.port and p.port != {"http": 80, "https": 443}[p.scheme] else ""
    host = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
    return f"{p.scheme}://{host}{port}"


def twins(a: str, b: str) -> bool:
    """Is `b` the address that `a` moves to: the same site with or without "www.", and not less secure?"""
    x, y = urlsplit(a), urlsplit(b)
    bare = (x.hostname or "").removeprefix("www.") == (y.hostname or "").removeprefix("www.") != ""
    return bare and x.port == y.port and y.scheme in (x.scheme, "https")


DETAILS = "details"  # no address looks like this, so it cannot be taken for a login


def _is_card(value: str) -> bool:
    digits = [int(c) for c in re.sub(r"[ -]", "", value)] if re.fullmatch(r"[\d -]{13,23}", value) else []
    return 13 <= len(digits) <= 19 and sum(d if i % 2 == 0 else d * 2 - 9 * (d > 4) for i, d in enumerate(reversed(digits))) % 10 == 0


_SEALED = b"DPAPI1:"


def _dpapi(name: str, data: bytes) -> bytes:
    """Windows' own protection: only this Windows account can open what it sealed, on this computer."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    held = ctypes.create_string_buffer(data, len(data))
    given, out = Blob(len(data), ctypes.cast(held, ctypes.POINTER(ctypes.c_char))), Blob()
    call = getattr(ctypes.WinDLL("crypt32", use_last_error=True), name)
    if not call(ctypes.byref(given), None, None, None, None, 1, ctypes.byref(out)):  # 1: never show a window
        raise OSError(ctypes.get_last_error(), f"{name} did not work")
    try:
        return ctypes.string_at(out.data, out.size)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(out.data)


def seal(key: bytes) -> bytes:
    return _SEALED + base64.b64encode(_dpapi("CryptProtectData", key))


def unseal(text: bytes) -> bytes:
    return _dpapi("CryptUnprotectData", base64.b64decode(text.removeprefix(_SEALED)))


class Vault:
    """Key: AGENTSEC_VAULT_PASSPHRASE when set, otherwise a key file for this user only, sealed by Windows where that is the system."""

    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir(parents=True, exist_ok=True)
        self._file = folder / "vault.bin"
        self._leases: dict[str, str] = {}
        self._held: dict[str, tuple[str, str]] = {}  # logins given for one run, never written to disk
        from cryptography.fernet import Fernet  # here, because the Android app has its own encrypted store

        self._fernet = Fernet(self._key())

    def _private_file(self, name: str, make) -> bytes:
        path = self.folder / name
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(make())
        return path.read_bytes()

    def _account_key(self, make) -> bytes:
        """File rights do not keep others out on Windows, so there the key is sealed. A key from before is sealed on first use."""
        kept = self._private_file("vault.key", make)
        if sys.platform != "win32":
            return kept
        if kept.startswith(_SEALED):
            try:
                return unseal(kept)
            except OSError:
                raise PermissionError("the saved logins belong to another Windows account or computer") from None
        try:
            sealed = seal(kept)
            if unseal(sealed) == kept:
                tmp = self.folder / "vault.key.tmp"
                tmp.write_bytes(sealed)
                os.replace(tmp, self.folder / "vault.key")
        except OSError:
            pass  # it stays as it was, and the logins can still be opened
        return kept

    def _key(self) -> bytes:
        from cryptography.fernet import Fernet
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

        phrase = os.environ.get("AGENTSEC_VAULT_PASSPHRASE")
        if not phrase:
            return self._account_key(Fernet.generate_key)
        salt = self._private_file("vault.salt", lambda: secrets.token_bytes(16))
        return base64.urlsafe_b64encode(Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(phrase.encode()))

    def _load(self) -> dict[str, dict[str, str]]:
        from cryptography.fernet import InvalidToken

        if not self._file.exists():
            return {}
        try:
            return json.loads(self._fernet.decrypt(self._file.read_bytes()))
        except InvalidToken:
            raise PermissionError("the vault cannot be opened with this key or passphrase") from None

    def _save(self, data: dict[str, dict[str, str]]) -> None:
        tmp = self._file.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(self._fernet.encrypt(json.dumps(data).encode()))
        os.replace(tmp, self._file)

    def store(self, url: str, username: str, password: str) -> str:
        origin = origin_of(url)
        data = self._load()
        data[origin] = {"username": username, "password": password}
        self._save(data)
        return origin

    def forget(self, url: str) -> None:
        data = self._load()
        if data.pop(origin_of(url), None):
            self._save(data)

    def origins(self) -> list[str]:
        return sorted(k for k in self._load() if k != DETAILS)

    def details(self) -> dict[str, str]:
        """What the user saved about themselves for filling in forms, such as a name or an address."""
        return dict(self._load().get(DETAILS, {}))

    def keep_detail(self, name: str, value: str) -> None:
        """An empty value removes it. Secrets do not belong here: these values are typed into pages."""
        name, value = " ".join(re.sub(r"[{}\[\]]", " ", name).split())[:40], " ".join(value.split())[:300]
        if not name:
            raise ValueError("Give this detail a name, such as Phone.")
        if value and (is_secret(name) or _is_card(value)):
            raise ValueError("Passwords, PINs and card numbers are not kept here. Save a password under Saved logins.")
        data = self._load()
        mine = {k: v for k, v in data.get(DETAILS, {}).items() if k.lower() != name.lower()}
        data[DETAILS] = {**mine, **({name: value} if value else {})}
        self._save(data)

    def lease(self, url: str, login: tuple[str, str] | None = None) -> str | None:
        """An opaque handle. It says nothing about the credentials behind it."""
        origin = origin_of(url)
        if login is None:
            saved = self._load()
            origin = next((o for o in (origin, *saved) if o in saved and twins(o, origin)), "")
            if not origin:
                return None
        handle = "cred_" + secrets.token_hex(8)
        if login:
            self._held[handle] = login
        self._leases[handle] = origin
        return handle

    def revoke(self, handle: str | None) -> None:
        self._leases.pop(handle or "", None)
        self._held.pop(handle or "", None)

    def reveal(self, handle: str, page_origin: str) -> tuple[str, str]:
        """Privileged. Refuses any page that is not the portal the credentials belong to."""
        origin = self._leases.get(handle)
        if origin is None:
            raise PermissionError("credential handle is not active")
        if not twins(origin, page_origin):
            raise PermissionError("credentials belong to a different site")
        if handle in self._held:
            return self._held[handle]
        entry = self._load()[origin]
        return entry["username"], entry["password"]
