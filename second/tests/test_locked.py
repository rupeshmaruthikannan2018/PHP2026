"""The database file locked with a password."""

import stat
import subprocess
import sys

import pytest

from second_memory import Memory
from second_memory.cli import main
from second_memory.pool import MemoryPool

locked = pytest.importorskip("second_memory.locked")
if locked.cipher is None:
    pytest.skip("needs sqlcipher3", allow_module_level=True)
KEY = b"k" * 32
SECRET = "it's \"long\" என் ரகசியம்"


def files(folder):
    return b"".join(f.read_bytes() for f in folder.iterdir())


def fill(path, password=None):
    with Memory(path, key=KEY, password=password) as m:
        m.remember("a", "I live in Pune.", origin="user")
        m.remember("a", "I moved to Chennai.", origin="user")
        m.remember("a", "My locker code is 4412.", origin="user")


def test_nothing_readable_is_in_the_files(tmp_path):
    with Memory(tmp_path / "m.db", key=KEY, password=SECRET) as m:
        m.remember("a", "My locker code is 4412.", origin="user")
        raw = files(tmp_path)  # with the write-ahead log still there
        assert b"locker" not in raw and b"SQLite format" not in raw and SECRET.encode() not in raw
    with Memory(tmp_path / "m.db", key=KEY, password=SECRET) as m:
        assert "4412" in m.recall("a", "locker code").hits[0].item.text and m.verify().ok
        assert m.forget("a", contains="locker").verified and not m.items("a")


@pytest.mark.parametrize("password", [None, "wrong"])
def test_without_the_password_it_does_not_open(tmp_path, password):
    fill(tmp_path / "m.db", SECRET)
    with pytest.raises(PermissionError):
        Memory(tmp_path / "m.db", key=KEY, password=password)
    with Memory(tmp_path / "m.db", key=KEY, password=SECRET) as m:
        assert m.verify().ok


def test_an_ordinary_file_becomes_an_encrypted_one(tmp_path):
    path = tmp_path / "m.db"
    fill(path)
    with Memory(path, key=KEY) as m:
        before = m.export("a")
    with pytest.raises(ValueError, match="not encrypted yet"):
        Memory(path, key=KEY, password=SECRET)
    locked.encrypt(path, SECRET)
    assert b"Chennai" not in files(tmp_path) and [f.name for f in tmp_path.iterdir()] == ["m.db"]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    with Memory(path, key=KEY, password=SECRET) as m:
        assert m.export("a") | {"exported": ""} == before | {"exported": ""}
        assert m.verify().ok and "Chennai" in m.recall("a", "where do i live").hits[0].item.text
        m.remember("a", "I moved to Salem.", origin="user")
        assert m.profile("a")["user"]["home"] == "Salem"


def test_a_file_in_use_is_left_as_it_was(tmp_path):
    path = tmp_path / "m.db"
    fill(path)
    hold = ("import sys; from second_memory import Memory; m = Memory(sys.argv[1], key=b'k' * 32); "
            "m.items('a'); print('open', flush=True); sys.stdin.read()")
    with subprocess.Popen([sys.executable, "-c", hold, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as other:
        assert other.stdout.readline()
        with pytest.raises(ValueError, match="another program"):
            locked.encrypt(path, SECRET)
        other.stdin.close()
    assert locked.is_plain(path) and not (tmp_path / "m.db.new").exists()
    with Memory(path, key=KEY) as m:
        assert m.verify().ok


def test_the_password_can_be_changed(tmp_path):
    fill(tmp_path / "m.db", "old")
    with pytest.raises(PermissionError):
        locked.change(tmp_path / "m.db", "wrong", "new")
    locked.change(tmp_path / "m.db", "old", "new")
    with pytest.raises(PermissionError):
        Memory(tmp_path / "m.db", key=KEY, password="old")
    with Memory(tmp_path / "m.db", key=KEY, password="new") as m:
        assert m.verify().ok


def test_damage_is_noticed(tmp_path):
    fill(tmp_path / "m.db", SECRET)
    raw = bytearray((tmp_path / "m.db").read_bytes())
    raw[2000] ^= 1
    (tmp_path / "m.db").write_bytes(raw)
    with pytest.raises(PermissionError):
        Memory(tmp_path / "m.db", key=KEY, password=SECRET)


def test_one_file_per_user(tmp_path):
    with MemoryPool(tmp_path, key=KEY, password=SECRET) as pool, pool.use("anna") as m:
        m.remember("anna", "My locker code is 4412.", origin="user")
        assert b"locker" not in files(tmp_path)


def test_from_the_command_line(tmp_path, monkeypatch, capsys):
    base = ["--db", str(tmp_path / "m.db"), "--key-file", str(tmp_path / "key"), "--model-folder", "off"]
    monkeypatch.delenv("SECOND_PASSWORD", raising=False)
    assert main([*base, "add", "I live in Pune."]) == 0
    answers = iter(["one", "two", "pass", "pass", "pass"])
    monkeypatch.setattr("getpass.getpass", lambda _: next(answers))
    assert main([*base, "encrypt"]) == 2  # typed differently the second time
    assert main([*base, "encrypt"]) == 0
    assert main([*base, "facts"]) == 2 and "encrypted" in capsys.readouterr().err
    assert main([*base, "--password", "facts"]) == 0 and "Pune" in capsys.readouterr().out
    monkeypatch.setenv("SECOND_PASSWORD", "nope")
    assert main([*base, "facts"]) == 2
