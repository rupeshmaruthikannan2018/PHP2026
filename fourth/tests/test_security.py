"""Attacks tried in our own security review. See SECURITY.md."""

import http.client
import json
import threading
import time

import pytest
from conftest import SMALL
from consenttrace import cli
from consenttrace.consent import ConsentManager
from consenttrace.coordinator import Offline
from consenttrace.crypto import Signer, canonical, sha
from consenttrace.notice import TEXT
from consenttrace.remote import Remote, make_party_server
from consenttrace.scenario import Run
from consenttrace.server import PAGE, make_server, policy
from consenttrace.store import PASSWORD, Locked, Store
from consenttrace.words import WORDS
from cryptography.exceptions import InvalidTag

SECRET = "correct horse battery"


def everything(folder):
    return b"".join(p.read_bytes() for p in folder.rglob("*") if p.is_file())


def test_locking_leaves_nothing_readable(tmp_path):
    path = tmp_path / "a.db"
    store = Store(path)
    store.put_many("note", [(i, {"text": f"Meena Iyer {i}"}) for i in range(500)])
    store.close()
    assert b"Meena" in everything(tmp_path)
    with pytest.raises(Locked, match="at least"):
        Store(path, "short")
    store = Store(path, SECRET)
    assert b"Meena" not in everything(tmp_path)
    store.put("note", "new", "Arjun Rao")
    assert store.get("note", 7) == {"text": "Meena Iyer 7"} and len(store.all("note")) == 501
    # One entry cannot be passed off as another.
    store._db.execute("UPDATE kv SET body=(SELECT body FROM kv WHERE id='1') WHERE id='2'")
    with pytest.raises(InvalidTag):
        store.get("note", 2)
    store._db.rollback()
    store.close()
    assert b"Arjun" not in everything(tmp_path)
    for wrong, why in (("", "locked"), (SECRET + "!", "wrong")):
        with pytest.raises(Locked, match=why):
            Store(path, wrong)
    Store(path, SECRET).close()


def test_a_whole_project_works_locked(tmp_path, monkeypatch, capsys):
    import sys
    monkeypatch.setitem(sys.modules, "rdatasets", None)
    monkeypatch.setenv(PASSWORD, SECRET)
    run = Run(tmp_path, "health", separate=True)  # the other programs get the password too
    try:
        run.set_up(400, SMALL)
        run.coordinator.train()
        run.coordinator.synthesise()
        run.coordinator.release()
        who = run.providers[0].consent_ids()[0]
        run.request("grievance", who, "a private complaint")
    finally:
        run.close()
    disk = everything(tmp_path)
    assert b"private complaint" not in disk and b'"wrap"' not in disk and b'"kappa"' not in disk
    monkeypatch.delenv(PASSWORD)
    monkeypatch.setattr("getpass.getpass", lambda *a: "not the password")
    assert cli.main(["serve", "--data", str(tmp_path)]) == 2
    assert "password is wrong" in capsys.readouterr().err


@pytest.fixture
def party():
    manager, boss = ConsentManager("cm", Store(":memory:"), lambda: 1.0), Signer()
    server = make_party_server("manager", manager, {"trainer": boss.public})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield manager, server.server_address[1], boss
    server.shutdown()
    server.server_close()


def post(port, body, signer, digest=None, size=None):
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    digest = digest or sha(body)
    link.request("POST", "/", body, {"X-Caller": signer.public, "X-Digest": digest, "Content-Length": str(size or len(body)),
                                     "X-Signature": signer.sign_detached(digest)})
    reply = link.getresponse()
    out = reply.status, reply.read()
    link.close()
    return out


def test_a_stranger_cannot_make_a_party_read_a_large_body(party):
    _, port, boss = party
    started = time.time()
    assert post(port, b"x", Signer(), size=200_000_000)[0] == 413
    # Naming a known caller does not help without its signature.
    stranger = Signer()
    known = boss.public
    stranger.public = known
    assert post(port, b"x", stranger, size=200_000_000)[0] == 413
    assert time.time() - started < 5


def test_a_signed_digest_does_not_cover_another_body(party):
    _, port, boss = party
    assert "may not" in json.loads(post(port, b"{}", boss, digest=sha(b"other"))[1])["error"]


def test_a_request_from_before_a_restart_is_not_done_again(party):
    manager, port, boss = party
    old = canonical({"to": manager.public, "method": "publish", "args": [], "at": time.time() - 30, "nonce": "n"})
    assert json.loads(post(port, old, boss)[1])["type"] == "Stale"
    assert manager.heads() == []


def test_an_old_request_counts_as_offline_for_the_caller(party, monkeypatch):
    manager, port, boss = party
    real = time.time
    monkeypatch.setattr("consenttrace.remote.time.time", lambda: real() - 30)
    with pytest.raises(Offline, match="send it again"):
        Remote("manager", "cm", f"http://127.0.0.1:{port}", manager.public, {"trainer": boss}).ping()


def test_only_our_own_script_may_run():
    page = PAGE.read_bytes()
    assert "script-src 'sha256-" in policy(page) and "script-src 'unsafe" not in policy(page)
    unix = page.replace(b"\r\n", b"\n")
    assert policy(unix) == policy(unix.replace(b"\n", b"\r\n"))  # Windows line ends hash the same
    assert policy(unix) != policy(unix.replace(b"<script>", b"<script>evil();"))


def test_the_notice_names_the_button_as_the_page_shows_it():
    for code, words in WORDS.items():
        assert f"“{words['Withdraw consent']}”" in TEXT[code]["keep"]


def test_every_opening_of_a_record_is_written_down(make_run):
    run = make_run()
    server, url = make_server({"health": run}, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    token, port = url.split("#")[1], server.server_address[1]

    def call(path, key, body=None):
        link = http.client.HTTPConnection("127.0.0.1", port)
        link.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None,
                     {"X-Token": key})
        out = json.loads(link.getresponse().read())
        link.close()
        return out

    try:
        who = run.providers[0].consent_ids()[0]
        call(f"/api/person?id={who}", token)
        mine = call("/api/link", token, {"id": who})["token"]
        call("/api/person", mine)
        call("/api/person?id=nobody", token)  # nothing was opened, so nothing to write
        assert [(v["who"], v["what"], v["consentId"]) for v in call("/api/duties", token)["visits"]] == [
            ("The person", "opened the record", who), ("The operator", "made a personal link", who),
            ("The operator", "opened the record", who)]
        run.test_clock.now += 366 * 86400
        run.housekeep()
        assert run.desk.visits() == []
    finally:
        server.shutdown()
        server.server_close()
