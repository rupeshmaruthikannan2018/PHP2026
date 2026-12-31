"""One password-locked file with everything a project keeps on this computer.

A backup is a copy from one moment. Withdrawals made later are not in it, so restoring an old
one brings people back who have left. So a restored project is on hold until its later withdrawals are
brought in and somebody confirms that none is missing.
"""

import io
import json
import secrets
import time
import zipfile
from pathlib import Path, PurePosixPath

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .store import Hold

MAGIC = b"consenttrace-backup/1\n"
SHORTEST = 10


class BackupError(Exception):
    pass


def _key(password, salt):
    return Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(password.encode())


def save(folder, names, out, password):
    if len(password) < SHORTEST:
        raise BackupError(f"please use a password of at least {SHORTEST} characters")
    folder, names = Path(folder), [n for n in names if (Path(folder) / n).is_dir()]
    if not names:
        raise BackupError(f"there is nothing to back up in {folder}")
    holds, packed = [], io.BytesIO()
    try:
        for name in names:
            holds.append(Hold(folder / f"{name}.lock"))
        with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("backup.json", json.dumps({"at": time.time(), "projects": names}))
            for path in sorted(p for n in names for p in (folder / n).rglob("*") if p.is_file()):
                z.write(path, path.relative_to(folder).as_posix())
    finally:
        for hold in holds:
            hold.release()
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    locked = AESGCM(_key(password, salt)).encrypt(nonce, packed.getvalue(), MAGIC)
    with open(out, "xb") as f:
        f.write(MAGIC + salt + nonce + locked)
    return names


def restore(file, folder, password):
    """Returns (names, when the backup was made). Never writes over an existing project."""
    data, folder = Path(file).read_bytes(), Path(folder)
    if not data.startswith(MAGIC):
        raise BackupError(f"{file} is not a ConsentTrace backup")
    data = data[len(MAGIC):]
    try:
        packed = AESGCM(_key(password, data[:16])).decrypt(data[16:28], data[28:], MAGIC)
    except (InvalidTag, ValueError) as error:
        raise BackupError("the password is wrong, or the file is damaged") from error
    with zipfile.ZipFile(io.BytesIO(packed)) as z:
        about = json.loads(z.read("backup.json"))
        for name in about["projects"]:
            if (folder / name).exists():
                raise BackupError(f"{folder / name} already exists. Restore into another folder with --data")
        for name in z.namelist():
            parts = PurePosixPath(name).parts
            if name != "backup.json" and (parts[0] not in about["projects"] or ".." in parts):
                raise BackupError("the backup holds a file that does not belong there")
        folder.mkdir(parents=True, exist_ok=True)
        z.extractall(folder, [n for n in z.namelist() if n != "backup.json"])
    for name in about["projects"]:  # nothing is trained or served until later withdrawals are in
        (folder / name / "restored.json").write_text(json.dumps({"at": about["at"]}), encoding="utf-8")
    return about["projects"], about["at"]
