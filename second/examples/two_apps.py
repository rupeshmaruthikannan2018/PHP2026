"""Two assistants share one memory over HTTP. Each sees only what the owner allowed."""

import json
import secrets
import threading
import urllib.request

from second_memory import Memory, apps
from second_memory.server import Access, make_server


def main() -> None:
    with Memory(key=secrets.token_bytes(32)) as memory:
        owner = secrets.token_urlsafe(24)
        server = make_server(memory, {owner: Access("me", "owner")}, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def call(key: str, path: str, body: dict | None = None) -> dict:
            request = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/api/{path}",
                                             json.dumps(body).encode() if body else None, {"Authorization": f"Bearer {key}"})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=30) as answer:
                return json.load(answer)

        for text in ("I take insulin for my diabetes.", "I like window seats."):
            call(owner, "remember", {"text": text})

        # The owner makes these keys on the page, under Settings, Connected apps.
        health, health_key = apps.add(memory, "me", "Health coach", sees=["health"])
        travel, travel_key = apps.add(memory, "me", "Travel planner")

        for name, key in (("Health coach", health_key), ("Travel planner", travel_key)):
            for question in ("insulin", "seats"):
                found = call(key, "recall", {"query": f"what about {question}?", "session": "talk-1"})["memories"]
                print(f"{name} asks about {question}:", question in str(found))

        for app in (health, travel):
            print(f"{app.name} read:", sorted({t for v in apps.visits(memory, "me", app.id) for t in v["texts"]}))
        server.shutdown()


if __name__ == "__main__":
    main()
