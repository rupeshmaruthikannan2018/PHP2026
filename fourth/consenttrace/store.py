"""A small SQLite key-value and log store. Each party opens its own file."""

import json
import os
import sqlite3
import threading
from contextlib import contextmanager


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
    def __init__(self, path):
        self.path = str(path)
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
        rows = [(kind, str(k), json.dumps(v, ensure_ascii=False)) for k, v in pairs]
        with self.together():
            self._db.executemany("INSERT OR REPLACE INTO kv VALUES (?,?,?)", rows)

    def get(self, kind, key, default=None):
        with self._lock:
            row = self._db.execute(
                "SELECT body FROM kv WHERE kind=? AND id=?", (kind, str(key))
            ).fetchone()
        return json.loads(row[0]) if row else default

    def all(self, kind):
        with self._lock:
            rows = self._db.execute(
                "SELECT id, body FROM kv WHERE kind=? ORDER BY rowid", (kind,)
            ).fetchall()
        return {k: json.loads(v) for k, v in rows}

    def delete(self, kind, key):
        with self.together():
            self._db.execute("DELETE FROM kv WHERE kind=? AND id=?", (kind, str(key)))
            self._wiped = True

    def close(self):
        self._db.close()
