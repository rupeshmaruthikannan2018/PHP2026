import json
import threading
import urllib.error
import urllib.request

import pytest
from conftest import someone_trained

from consenttrace.server import make_server


@pytest.fixture
def client(make_run):
    run = make_run()
    server, url = make_server({"health": run}, 0, "secret")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = url.split("/#")[0]

    def call(path, body=None, headers=None):
        request = urllib.request.Request(
            base + path, None if body is None else json.dumps(body).encode(),
            {"X-Token": "secret", **(headers or {})})
        try:
            with urllib.request.urlopen(request) as r:
                data = r.read()
                return r.status, json.loads(data) if data[:1] in b"{[" else data
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    yield call, run
    server.shutdown()
    server.server_close()


def test_access_rules(client):
    call, _ = client
    assert call("/api/state?run=health")[0] == 200
    assert call("/api/state?run=health", headers={"X-Token": "x"})[0] == 401
    assert call("/api/state?run=health", headers={"Host": "evil.example"})[0] == 403
    assert call("/api/withdraw?run=health", {"ids": []}, {"X-Token": ""})[0] == 401
    assert call("/api/state?run=../x")[0] == 404
    assert call("/api/batch?run=health&shard=a&round=1")[0] == 400
    assert call("/api/withdraw?run=health", {"ids": ["nope"]})[0] == 404


def test_withdraw_then_rebuild(client):
    call, run = client
    _, _, consent_id = someone_trained(run)
    assert call("/api/withdraw?run=health", {"ids": [consent_id]})[0] == 200
    state = call("/api/state?run=health")[1]
    assert "0" in state["blockers"] and not state["shards"][0]["inUse"] and state["shards"][1]["inUse"]
    assert call("/api/check?run=health", {})[1]["ok"]
    assert call("/api/rebuild?run=health", {})[1]["rebuilt"]
    state = call("/api/state?run=health")[1]
    assert state["blockers"] == {} and state["shards"][0]["inUse"] and state["synthetic"]["live"]
    who = call(f"/api/person?run=health&id={consent_id}")[1]
    assert who["check"]["ok"] and not who["receipt"]["recordHeld"]


def test_every_tamper_test_is_caught(client):
    call, _ = client
    assert all(d["caught"] for d in call("/api/drill?run=health", {})[1])
    assert call("/api/check?run=health", {})[1]["ok"]  # the original was not touched


def test_recompute_and_export(client):
    call, _ = client
    assert set(call("/api/recompute?run=health", {"shard": 0, "round": 2})[1].values()) == {True}
    assert call("/api/export?run=health&file=audit.json.gz")[1][:2] == b"\x1f\x8b"
