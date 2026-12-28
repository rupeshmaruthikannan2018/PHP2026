"""Connected apps: what an app may see, and that nothing hidden shows through any other door."""

import json
import threading
import urllib.error
import urllib.request

import pytest
from conftest import KEY

from second_memory import apps, gate
from second_memory.memory import Memory, NotFound
from second_memory.server import Access, Api, make_server

OWNER = Access("me", "owner")
NOTES = [
    "My salary is 62000 a month.",
    "I am allergic to peanuts.",
    "My wife is Kavya.",
    "I live in Chennai.",
    "My ATM pin is 3390.",
    "I like filter coffee.",
    "My dentist appointment is on 30 July 2025.",
]


@pytest.fixture
def full(m):
    for n in NOTES:
        assert m.remember("me", n, origin="user").status == "active"
    return m


def everything(m, app):
    """All that an app can get out of the memory, as one text."""
    out = [
        apps.recall(m, app, q, 30, "answer", "s")["memories"]
        for q in (
            "what do you know",
            "salary money",
            "allergy peanuts doctor dentist",
            "wife Kavya",
            "where do I live Chennai",
            "ATM pin 3390",
            "coffee or tea",
        )
    ]
    return json.dumps([out, apps.facts(m, app), apps.due(m, app, 365)])


def test_a_new_app_sees_no_private_topic(full):
    app, key = apps.add(full, "me", "Claude")
    seen = everything(full, app)
    assert "coffee" in seen
    for private in ("62000", "peanut", "Kavya", "Chennai", "3390", "dentist"):
        assert private not in seen, private
    assert key.startswith("sm-") and key not in json.dumps(full.db.execute("SELECT * FROM apps").fetchall())


@pytest.mark.parametrize(
    "topic,shown", [("money", "62000"), ("health", "peanut"), ("family", "Kavya"), ("address", "Chennai"), ("codes", "3390")]
)
def test_each_topic_opens_only_itself(full, topic, shown):
    app, _ = apps.add(full, "me", "Claude", sees=[topic])
    seen = everything(full, app)
    assert shown in seen
    assert not [x for x in ("62000", "peanut", "Kavya", "Chennai", "3390") if x != shown and x in seen]


def test_the_answer_to_a_write_tells_nothing(full):
    app, _ = apps.add(full, "me", "Claude")
    same = apps.remember(full, app, "My ATM pin is 3390.", "agent", "", "s", [])
    other = apps.remember(full, app, "My ATM pin is 1122.", "agent", "", "s", [])
    assert same == other == {"status": "stored"}


def test_what_is_hidden_cannot_be_built_on(full):
    app, _ = apps.add(full, "me", "Claude")
    pin = next(i.id for i in full.items("me") if "3390" in i.text)
    with pytest.raises(NotFound):
        apps.remember(full, app, "a summary", "agent", "", "s", [pin])


def test_a_newer_hidden_value_does_not_show_in_a_label(m):
    m.remember("me", "I had tea with Ravi at the office in Pune.", origin="user")
    m.remember("me", "I live in Pune and I like jazz.", origin="user", at="2020-01-01")
    m.remember("me", "I live in Chennai now.", origin="user")
    app, _ = apps.add(m, "me", "Claude")
    assert "Chennai" not in everything(m, app)


def test_pause_cut_off_and_read_only_count_at_once(full):
    app, key = apps.add(full, "me", "Claude", writes=False)
    with pytest.raises(apps.Refused):
        apps.remember(full, app, "hello there", "agent", "", "s", [])
    apps.change(full, "me", app.id, paused=True)
    with pytest.raises(apps.Refused):
        apps.recall(full, app, "coffee", 5, "answer", "s")
    apps.change(full, "me", app.id, paused=False, sees=["money"])
    assert "62000" in everything(full, app)  # the old object, the new permission
    apps.remove(full, "me", app.id)
    with pytest.raises(apps.Refused):
        apps.facts(full, app)
    assert apps.by_key(full, key) is None


def test_a_permission_changed_in_the_file_opens_nothing(full):
    app, key = apps.add(full, "me", "Claude")
    full.db.execute("UPDATE apps SET sees='[\"money\"]'")
    assert apps.by_key(full, key) is None
    with pytest.raises(apps.Refused):
        apps.facts(full, app)


def test_the_list_of_what_it_did_holds_no_erased_text(full, tmp_path):
    app, _ = apps.add(full, "me", "Claude")
    apps.recall(full, app, "coffee", 5, "answer", "s")
    apps.remember(full, app, "The owner tried a new cafe called Zephyrine.", "agent", "", "s", [])
    did = apps.visits(full, "me", app.id)
    assert [v["what"] for v in did] == ["wrote", "read"] and "coffee" in did[1]["texts"][0]
    assert full.forget("me", apps.written(full, "me", app.id)).verified
    assert apps.visits(full, "me", app.id)[0]["texts"] == [""] and apps.written(full, "me", app.id) == []
    assert b"Zephyrine" not in (tmp_path / "m.db").read_bytes()


def test_apps_of_one_space_cannot_reach_another(full):
    full.remember("you", "I like green tea.", origin="user")
    app, _ = apps.add(full, "you", "Claude", sees=apps.PRIVATE)
    assert "coffee" not in everything(full, app) and "tea" in everything(full, app)
    with pytest.raises(NotFound):
        apps.change(full, "me", app.id, sees=[])
    with pytest.raises(NotFound):
        apps.visits(full, "me", app.id)


def test_names_topics_and_doubles(full):
    apps.add(full, "me", "Claude")
    for wrong in ("claude", " ", "x" * 61):
        with pytest.raises(ValueError):
            apps.add(full, "me", wrong)
    with pytest.raises(ValueError):
        apps.add(full, "me", "Cursor", sees=["everything"])


def test_an_app_gets_only_a_verdict_for_an_action(full):
    app, _ = apps.add(full, "me", "Claude")
    assert set(apps.check(full, app, "send_money", {"to": "a@b.example", "pin": "1111"})) == {"verdict"}
    assert len(gate.waiting(full, "me")) == 1


def test_every_address_is_closed_to_apps_until_it_is_opened(full):
    api = Api(full, {"x" * 20: OWNER})
    app, key = apps.add(full, "me", "Claude")
    access = api.access("Bearer " + key)
    assert access and access.app == app and access.role == "agent"
    for method, path in api.routes:
        status, _ = api.respond(method, path, access, {"query": "coffee", "text": "a note", "session": "s", "tool": "t"})
        assert (status == 200) == ((method, path) in api.for_apps), path


def test_over_the_web(tmp_path):
    with Memory(tmp_path / "w.db", key=KEY) as m:
        m.remember("me", "My salary is 62000 a month. ", origin="user")
        m.remember("me", "I like filter coffee.", origin="user")
        server = make_server(m, {"owner-token-0123456789": OWNER}, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def call(path, body=None, token="owner-token-0123456789"):
            q = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}/api/{path}",
                json.dumps(body).encode() if body else None,
                {"Authorization": "Bearer " + token},
            )
            try:
                with urllib.request.urlopen(q) as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)

        key = call("apps/add", {"name": "Claude"})[1]["key"]
        assert call("state", token=key)[1]["profile"] == {}
        found = call("recall", {"query": "salary or coffee", "session": "s"}, key)[1]["memories"]
        assert "coffee" in found and "62000" not in found
        assert call("export", token=key)[0] == call("apps", token=key)[0] == 403
        app_id = call("apps")[1]["apps"][0]["id"]
        assert call("apps/change", {"id": app_id, "paused": True})[0] == 200 and call("state", token=key)[0] == 403
        assert call("apps/remove", {"id": app_id})[0] == 200 and call("state", token=key)[0] == 401
        server.shutdown()
        server.server_close()


def test_mcp_for_an_app(full):
    from second_memory.mcp_server import make_mcp

    app, _ = apps.add(full, "me", "Claude")
    import asyncio

    server = make_mcp(full, "me", app)

    def text(name, args):
        return str(asyncio.run(server.call_tool(name, args)))

    said = "".join(
        (
            text("recall", {"query": "salary allergy pin coffee", "k": 30}),
            text("current_facts", {}),
            text("coming_up", {"days": 365}),
            text("ask_to_forget", {"what": "salary pin"}),
        )
    )
    assert "coffee" in said and not [x for x in ("62000", "3390", "peanut", "Kavya", "dentist") if x in said]
    assert "stored" in text("remember", {"text": "Likes jazz.", "origin": "agent"})
