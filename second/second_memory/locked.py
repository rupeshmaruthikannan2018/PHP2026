"""A database file that is encrypted with a password, by SQLCipher (AES-256, every page checked when it is read).

This needs the package ``sqlcipher3``: ``pip install "second-memory[encrypted]"``. Without it, or without a password,
the file is an ordinary SQLite file.
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Any

try:
    import sqlcipher3.dbapi2 as cipher
except ImportError:
    cipher = None

# SQLCipher brings its own exceptions, which are not those of the sqlite3 module.
ERRORS: tuple[type[Exception], ...] = (sqlite3.Error,) + ((cipher.Error,) if cipher else ())
OPERATIONAL: tuple[type[Exception], ...] = (sqlite3.OperationalError,) + ((cipher.OperationalError,) if cipher else ())
_PLAIN = b"SQLite format 3\x00"


def is_plain(path: str | Path) -> bool:
    """An ordinary file that anyone who has it can read."""
    file = Path(path)
    return file.is_file() and file.stat().st_size > 0 and file.open("rb").read(len(_PLAIN)) == _PLAIN


def _open(path: str | Path, password: str) -> Any:
    if cipher is None:
        raise ValueError('a password needs one more package: pip install "second-memory[encrypted]"')
    if not password:
        raise ValueError("the password is empty")
    db = cipher.connect(str(path), timeout=30, isolation_level=None, check_same_thread=False)
    db.execute(f"PRAGMA key={_quoted(password)}")
    try:
        db.execute("SELECT count(*) FROM sqlite_master").fetchone()
    except cipher.DatabaseError as e:
        db.close()
        if isinstance(e, cipher.OperationalError):  # locked by another process, or the disk
            raise
        raise PermissionError("this is not the password of the file, or the file is damaged") from None
    return db


def _quoted(text: str) -> str:
    if "\0" in text:
        raise ValueError("the password holds a character that is not allowed")
    return "'" + text.replace("'", "''") + "'"


def connect(path: str, password: str | None) -> Any:
    if password is None:
        if path != ":memory:" and Path(path).is_file() and Path(path).stat().st_size and not is_plain(path):
            raise PermissionError("this file is encrypted; give its password")
        return sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    if is_plain(path):
        raise ValueError("this file is not encrypted yet; run 'second-memory encrypt' first")
    return _open(path, password)


def encrypt(path: str | Path, password: str) -> None:
    """Turn an ordinary file into an encrypted one. The old file is replaced only when the new one has been read back."""
    file = Path(path)
    if not is_plain(file):
        raise ValueError(f"{file} is not an ordinary Second Memory file")
    new = file.with_name(file.name + ".new")
    new.unlink(missing_ok=True)
    new.touch(mode=0o600)
    try:
        _open(new, password).close()  # says what is wrong before anything is read
        db = cipher.connect(str(file), timeout=5, isolation_level=None)
        try:
            if not _alone(db):
                raise ValueError(f"another program is using {file}; stop it first")
            db.execute(f"ATTACH DATABASE ? AS locked KEY {_quoted(password)}", (str(new),))
            db.execute("SELECT sqlcipher_export('locked')").fetchall()
            tables = [r[0] for r in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL%'")]
            before = {t: db.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}
            db.execute("DETACH DATABASE locked")
        finally:
            db.close()
        check = _open(new, password)
        try:
            after = {t: check.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}
            whole = check.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        finally:
            check.close()
        if before != after or not whole:
            raise ValueError("the encrypted copy is not complete, so the old file was kept")
    except BaseException:
        new.unlink(missing_ok=True)
        raise
    old = file.with_name(file.name + ".old")
    os.replace(file, old)
    os.replace(new, file)
    # Best effort: a solid-state drive may keep old blocks all the same.
    with old.open("r+b") as f:
        left = old.stat().st_size
        while left > 0:
            left -= f.write(b"\0" * min(left, 1 << 20))
        f.flush()
        os.fsync(f.fileno())
    old.unlink()


def _alone(db: Any) -> bool:
    """SQLite gives up the write-ahead log only when no other program has the file open."""
    try:
        return bool(db.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete")
    except cipher.OperationalError:
        return False


def change(path: str | Path, old: str, new: str) -> None:
    """Give an encrypted file another password."""
    if not new:
        raise ValueError("the password is empty")
    db = _open(path, old)
    try:
        if not _alone(db):
            raise ValueError(f"another program is using {path}; stop it first")
        db.execute(f"PRAGMA rekey={_quoted(new)}")
    finally:
        db.close()
    _open(path, new).close()
