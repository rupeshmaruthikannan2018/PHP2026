"""A small SQLite key-value and log store. Each party opens its own file.

With a password every value is encrypted, the keys among them. What stays readable is the kind of
each entry, its ID (a pseudonym or a hash) and its size.
"""

import json
import os
import secrets
import sqlite3
import threading
from contextlib import contextmanager

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

PASSWORD = "CONSENTTRACE_LOCK"  # the environment variable, which the parties we start inherit
SHORTEST = 10


class Locked(Exception):
    pass


class InUse(Exception):
    pass


class Hold:
    """Keeps a second program away from the same data. The system lets go if we are killed."""

    def __init__(self, path):
        self._file = open(path, "a+b")  # noqa: SIM115 (held open on purpose)
        try:
            if os.name == "nt":
                import msvcrt
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self._file.close()
            raise InUse("this data is already open in another ConsentTrace window. "
                        "Use that window, or close it first") from error

    def release(self):
        self._file.close()


class Store:
    def __init__(self, path, password=None):
        self.path, self._box = str(path), None
        if self.path != ":memory:":
            os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._lock = threading.RLock()
        self._depth, self._wiped = 0, False
        # One wait for the disk per write instead of several. Windows is slow at these.
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        # Deleted personal data must not linger in free pages.
        self._db.execute("PRAGMA secure_delete=ON")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS kv (kind TEXT, id TEXT, body TEXT, PRIMARY KEY (kind, id))"
        )
        self._db.commit()
        if self.path != ":memory:":
            try:
                self._unlock(os.environ.get(PASSWORD) if password is None else password)
            except BaseException:
                self._db.close()
                raise

    def _raw(self, kind, key):
        return self._db.execute("SELECT body FROM kv WHERE kind=? AND id=?", (kind, key)).fetchone()

    def _unlock(self, password):
        row = self._raw("lock", "salt")
        if not password:
            if row:
                raise Locked("this data is locked with a password")
            return
        if not row and len(password) < SHORTEST:
            raise Locked(f"please use a password of at least {SHORTEST} characters")
        salt = bytes.fromhex(row[0]) if row else secrets.token_bytes(16)
        self._box = AESGCM(Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(password.encode()))
        if row:
            try:
                self._open("lock", "check", self._raw("lock", "check")[0])
            except InvalidTag as error:
                raise Locked("the password is wrong") from error
            return
        # The first time, encrypt what is already there: all of it, or nothing if we are stopped.
        with self.together():
            rows = self._db.execute("SELECT kind, id, body FROM kv").fetchall()
            self._db.executemany("UPDATE kv SET body=? WHERE kind=? AND id=?",
                                 [(self._close(k, i, body), k, i) for k, i, body in rows])
            self._db.executemany("INSERT INTO kv VALUES (?,?,?)", [
                ("lock", "check", self._close("lock", "check", '"ok"')), ("lock", "salt", salt.hex())])
        self._db.execute("VACUUM")  # leave no readable copy in unused parts of the file
        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()

    def relock(self, password):
        """Encrypt everything again under a new password, or under none of it if we are stopped."""
        if len(password) < SHORTEST:
            raise Locked(f"please use a password of at least {SHORTEST} characters")
        with self._lock:
            rows = [(k, i, self._open(k, i, body)) for k, i, body in
                    self._db.execute("SELECT kind, id, body FROM kv WHERE kind != 'lock'").fetchall()]
            salt, old = secrets.token_bytes(16), self._box
            self._box = AESGCM(Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(password.encode()))
            try:
                with self.together():
                    self._db.executemany("INSERT OR REPLACE INTO kv VALUES (?,?,?)", [
                        *((k, i, self._close(k, i, body if isinstance(body, str) else body.decode())) for k, i, body in rows),
                        ("lock", "check", self._close("lock", "check", '"ok"')), ("lock", "salt", salt.hex())])
            except BaseException:
                self._box = old
                raise
            self._db.execute("VACUUM")
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()

    def _close(self, kind, key, body):
        if self._box is None:
            return body
        nonce = secrets.token_bytes(12)
        return nonce + self._box.encrypt(nonce, body.encode(), f"{kind}|{key}".encode())

    def _open(self, kind, key, body):
        if self._box is None:
            return body
        return self._box.decrypt(body[:12], body[12:], f"{kind}|{key}".encode())

    @contextmanager
    def together(self):
        """Everything written inside is saved as one, or not at all if the program stops."""
        with self._lock:
            self._depth += 1
            try:
                yield
            except BaseException:
                if self._depth == 1:
                    self._db.rollback()
                raise
            else:
                if self._depth == 1:
                    self._db.commit()
                    if self._wiped:  # empty the write-ahead file too, which still holds the old copy
                        self._wiped = False
                        self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
            finally:
                self._depth -= 1

    def put(self, kind, key, obj):
        self.put_many(kind, [(key, obj)])

    def put_many(self, kind, pairs):
        rows = [(kind, str(k), self._close(kind, k, json.dumps(v, ensure_ascii=False))) for k, v in pairs]
        with self.together():
            self._db.executemany("INSERT OR REPLACE INTO kv VALUES (?,?,?)", rows)

    def get(self, kind, key, default=None):
        with self._lock:
            row = self._raw(kind, str(key))
        return json.loads(self._open(kind, key, row[0])) if row else default

    def all(self, kind):
        with self._lock:
            rows = self._db.execute(
                "SELECT id, body FROM kv WHERE kind=? ORDER BY rowid", (kind,)
            ).fetchall()
        return {k: json.loads(self._open(kind, k, v)) for k, v in rows}

    def delete(self, kind, key):
        with self.together():
            self._db.execute("DELETE FROM kv WHERE kind=? AND id=?", (kind, str(key)))
            self._wiped = True

    def close(self):
        self._db.close()
