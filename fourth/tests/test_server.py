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
        if body and "run" in body:
            path, body = f"{path}?run={body['run']}", {k: v for k, v in body.items() if k != "run"}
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
    assert call("/api/try", {"run": "health"}, {"X-Token": ""})[0] == 401
    assert call("/api/state?run=../x")[0] == 404
    assert call("/api/batch?run=health&shard=a&round=1")[0] == 400
    assert call("/api/request", {"run": "health", "kind": "erasure", "id": "nope"})[0] == 409


def test_withdraw_then_rebuild(client):
    call, run = client
    _, _, consent_id = someone_trained(run)
    assert call("/api/request", {"run": "health", "kind": "erasure", "id": consent_id})[0] == 200
    state = call("/api/state?run=health")[1]
    assert any(c["bad"] for c in state["shards"][0]["cells"]) and not state["shards"][0]["inUse"] and state["shards"][1]["inUse"]
    assert call("/api/check", {"run": "health"})[1]["ok"]
    assert call("/api/rebuild", {"run": "health"})[1]["rebuilt"]
    state = call("/api/state?run=health")[1]
    assert state["rebuildBy"] is None and state["shards"][0]["inUse"] and state["synthetic"]
    who = call(f"/api/person?run=health&id={consent_id}")[1]
    assert who["check"]["ok"] and who["access"]["custody"]["state"] == "sealed"


def test_every_tamper_test_is_caught(client):
    call, _ = client
    assert all(d["caught"] for d in call("/api/drill", {"run": "health"})[1])
    assert call("/api/check", {"run": "health"})[1]["ok"]  # the original was not touched


def test_batch_and_export(client):
    call, _ = client
    batch = call("/api/batch?run=health&shard=0&round=2")[1]
    assert all(p["confirmed"] for p in batch["parts"])
    assert call("/api/export?run=health&file=audit.json.gz")[1][:2] == b"\x1f\x8b"
    assert b"impact assessment" in call("/api/export?run=health&file=compliance.md")[1]
    assert call("/api/export?run=health&file=other")[0] == 404
    assert len(call("/api/rules?run=health")[1]) > 10


def test_joining_and_using_rights(client):
    call, run = client
    notice = call("/api/notice?run=health&provider=hospital-b&language=ta")[1]
    assert "hospital-b" in notice["who"] and len(notice["items"]) == 7
    values = {"age": 61, "sex": "F", "kappa": 1.2, "lambda": 1.4, "mgus": 0, "death": 0}
    form = {"run": "health", "provider": "hospital-b", "language": "ta", "agree": True, "adult": True,
            "values": values, "name": "Meena Iyer", "note": "Meena Iyer: creatinine 1.1"}
    assert call("/api/enrol", {**form, "agree": False})[1] == {"consentId": None}
    assert run.manager.counts()["refused"] == 1
    assert call("/api/enrol", {**form, "adult": False})[0] == 409
    assert call("/api/enrol", {**form, "values": {**values, "age": 15}})[0] == 409
    assert call("/api/enrol", {**form, "values": {**values, "sex": "Q"}})[0] == 409
    assert call("/api/enrol", {**form, "note": "id 1 2 3 4 5 6 7 8 9 9 9 9 9 9 9 9 9"})[0] == 409
    consent_id = call("/api/enrol", form)[1]["consentId"]
    who = call(f"/api/person?run=health&id={consent_id}")[1]
    assert who["access"]["record"] == {**values, "creatinine": 1.1} and who["check"]["ok"]

    def ask(kind, **extra):
        return call("/api/request", {"run": "health", "kind": kind, "id": consent_id, **extra})

    assert ask("correction", changes={"age": 62})[0] == 200
    assert ask("correction", changes={"name": "x"})[0] == 409
    assert ask("grievance", text=" ")[0] == 409
    ticket = ask("grievance", text="Too slow")[1]
    assert ticket["due"] - ticket["at"] == 90 * 86400
    assert call("/api/answer", {"run": "health", "id": ticket["id"], "text": "Sorry"})[0] == 200
    who = call(f"/api/person?run=health&id={consent_id}")[1]
    assert who["access"]["record"]["age"] == 62 and len(who["access"]["requests"]) == 2
    assert call("/api/check", {"run": "health"})[1]["ok"]


def test_breach_duties(client):
    call, run = client
    facts = dict.fromkeys(["nature", "extent", "place", "consequences", "measures", "advice"], "words")
    assert call("/api/breach", {"run": "health", "provider": "hospital-a",
                                "facts": {**facts, "place": ""}})[0] == 409
    made = call("/api/breach", {"run": "health", "provider": "hospital-a", "facts": facts})[1]
    b = call("/api/duties?run=health")[1]["breaches"][0]
    assert b["affected"] == len(run.providers[0].consent_ids())
    due = {k: round(d["due"] - b["awareAt"]) for k, d in b["duties"].items()}
    assert due == {"people": 0, "board": 0, "certin": 6 * 3600, "boardFull": 72 * 3600}
    assert call("/api/duty", {"run": "health", "id": made["id"], "duty": "certin"})[0] == 200
    run.test_clock.now += 80 * 3600
    assert set(call("/api/duties?run=health")[1]["breaches"][0]["late"]) == {"people", "board", "boardFull"}


def test_full_breach_report_can_be_completed(client):
    call, run = client
    facts = dict.fromkeys(["nature", "extent", "place", "consequences", "measures", "advice"], "words")
    made = call("/api/breach", {"run": "health", "provider": "hospital-a", "facts": facts})[1]
    assert call("/api/state?run=health")[1]["openDuties"] == 4
    later = {"cause": "Door left open", "who": "Unknown", "prevention": "New lock", "nature": "changed"}
    assert call("/api/breach-facts", {"run": "health", "id": made["id"], "facts": later})[0] == 200
    call("/api/duty", {"run": "health", "id": made["id"], "duty": "people"})
    b = call("/api/duties?run=health")[1]["breaches"][0]
    assert "to be completed" not in b["letters"]["boardFull"] and b["facts"]["nature"] == "words"
    call("/api/duty", {"run": "health", "id": made["id"], "duty": "boardFull"})
    assert call("/api/breach-facts", {"run": "health", "id": made["id"], "facts": later})[0] == 409


def test_withdrawal_counts_even_if_a_provider_is_offline(client):
    from consenttrace.coordinator import Offline
    call, run = client
    _, _, consent_id = someone_trained(run)
    gone = run.providers[2]

    def away(*args):
        raise Offline("hospital-c did not answer")

    for name in ("erase_ended", "tainted", "summary"):
        setattr(gone, name, away)
    code, said = call("/api/request", {"run": "health", "kind": "erasure", "id": consent_id})
    assert code == 200 and "offline" in said["answer"] and run.manager.revoked_at(consent_id)
    state = call("/api/state?run=health")[1]
    assert not state["known"] and not any(s["inUse"] for s in state["shards"])


def test_consent_form_is_in_the_persons_language(client):
    call, _ = client
    words = call("/api/state?run=health")[1]["languages"]
    assert {len(v) for v in words.values()} == {10} and len({v["yes"] for v in words.values()}) == 3


def test_choices_renewal_and_proof_of_removal(client):
    call, run = client
    _, _, consent_id = someone_trained(run)
    state = call("/api/state?run=health")[1]
    assert state["plan"] is None and state["useLimits"] == [2, 5] and state["endingSoon"]
    listed = call("/api/consents?run=health&only=ending")[1]
    assert listed["total"] == state["endingSoon"]
    assert call(f"/api/person?run=health&id={listed['items'][0]['consentId']}")[1]["endsSoon"]
    renew = {"run": "health", "id": consent_id, "language": "en", "synthetic": True}
    assert call("/api/renew", {**renew, "maxUses": 7})[0] == 409
    new = call("/api/renew", {**renew, "maxUses": 5})[1]["consentId"]
    who = call(f"/api/person?run=health&id={new}")[1]
    assert who["check"]["ok"] and who["receipt"]["consent"]["permission"]["maxUses"] == 5
    assert call(f"/api/standard?run=health&id={new}")[1]["dct:identifier"] == new
    call("/api/request", {"run": "health", "kind": "erasure", "id": new})
    assert call("/api/state?run=health")[1]["plan"]["steps"] > 0
    assert call("/api/removal", {"run": "health", "id": new})[0] == 409
    call("/api/rebuild", {"run": "health"})
    assert call("/api/removal", {"run": "health", "id": new})[0] == 200
    who = call(f"/api/person?run=health&id={new}")[1]
    assert who["check"]["ok"] and who["receipt"]["removal"]
    assert call("/api/state?run=health")[1]["before"]


def test_a_personal_link_opens_only_that_persons_page(client):
    call, run = client
    _, _, consent_id = someone_trained(run)
    other = next(c for p in run.providers for c in p.consent_ids() if c != consent_id)
    old = call("/api/link", {"run": "health", "id": consent_id})[1]["token"]
    mine = {"X-Token": call("/api/link", {"run": "health", "id": consent_id})[1]["token"]}
    assert call("/api/me", headers={"X-Token": old})[0] == 401  # replaced by the newer one
    assert call("/api/me", headers={"X-Token": "me-guess"})[0] == 401
    me = call("/api/me", headers=mine)[1]
    assert me["me"] and "parties" not in me and set(me["words"]) == {"hi", "ta"}
    # Asking for somebody else still gives one's own page.
    assert call(f"/api/person?run=health&id={other}", headers=mine)[1]["receipt"]["consent"][
        "consentId"] == consent_id
    for path in ("/api/state", "/api/consents", "/api/duties", "/api/batch?shard=0&round=1",
                 "/api/export?file=audit.json.gz"):
        assert call(path, headers=mine)[0] == 403
    for path in ("/api/link", "/api/rebuild", "/api/lawful", "/api/answer"):
        assert call(path, {"id": other}, mine)[0] == 403
    assert call("/api/renew", {"id": other, "language": "hi", "maxUses": 2, "synthetic": True}, mine)[0] == 200
    assert call("/api/request", {"id": other, "kind": "erasure"}, mine)[0] == 200
    assert run.manager.revoked_at(consent_id) and not run.manager.revoked_at(other)


def test_a_breach_notice_reaches_the_affected_people(client):
    call, run = client
    facts = dict.fromkeys(["nature", "extent", "place", "consequences", "measures", "advice"], "words")
    made = call("/api/breach", {"run": "health", "provider": "hospital-a", "facts": facts})[1]
    a, b = run.providers[0].consent_ids()[0], run.providers[1].consent_ids()[0]

    def told(consent_id):
        return call(f"/api/person?run=health&id={consent_id}")[1]["access"]["breaches"]

    assert told(a) == []
    call("/api/duty", {"run": "health", "id": made["id"], "duty": "people"})
    assert "data breach at hospital-a" in told(a)[0]["text"] and told(b) == []


def test_every_text_on_the_personal_page_is_translated():
    import re

    from consenttrace.server import PAGE
    from consenttrace.words import WORDS
    source = PAGE.read_text(encoding="utf-8")
    used = set(re.findall(r'\bt\((?:[\w .!]+\? )?"([^"]+)"', source))
    assert len(used) > 30 and used <= set(WORDS["hi"])
    assert all(WORDS["hi"].values()) and all(WORDS["ta"].values())
    for words in WORDS.values():
        for english, other in words.items():
            assert set(re.findall(r"\{\d\}", english)) == set(re.findall(r"\{\d\}", other)), english


def test_a_connected_system_can_only_ask_and_confirm(client):
    call, run = client
    _, _, who = someone_trained(run)
    made = call("/api/system", {"run": "health", "name": "Hospital"})[1]
    key = {"X-Token": made["key"]}
    assert call(f"/api/status?consent={who}", headers=key)[1]["live"]
    call("/api/request", {"run": "health", "kind": "erasure", "id": who})
    assert call(f"/api/status?consent={who}", headers=key)[1]["why"] == "withdrawn"
    events = call("/api/events?id=someone-else", headers=key)[1]["events"]
    earlier = set(run.manager.withdrawn_ids()) - {who}  # it is told about those before it was connected too
    assert {e["consentId"] for e in events} == {who, *earlier} and events[-1]["consentId"] == who
    assert call("/api/events", {"events": [e["id"] for e in events]}, key)[1]["confirmed"] == len(events)
    assert call("/api/events", headers=key)[1]["events"] == []
    for path, body in (("/api/state", None), ("/api/person?id=" + who, None), ("/api/rebuild", {})):
        assert call(path, body, key)[0] == 403
    assert made["key"] not in json.dumps(call("/api/duties?run=health")[1])
    assert call("/api/system-remove", {"run": "health", "id": made["id"]})[0] == 200
    assert call(f"/api/status?consent={who}", headers=key)[0] == 401
    assert call("/api/system", {"run": "health", "name": "x", "url": "http://x.example"})[0] == 409
