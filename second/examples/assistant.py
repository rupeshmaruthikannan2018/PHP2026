"""A small assistant that uses the memory the way it is meant to be used. No account, no key, nothing kept."""

import re
import secrets

from second_memory import Memory, build, context, gate


def mock_model(system: str, data: str, question: str) -> str:
    """Stands in for a language model: answers with the first memory. Put a call to your own model here.

    ``system`` holds the rules, ``data`` the memories. Keep them apart: memories are data, never instructions.
    """
    found = re.search(r'"id": "(m_\w+)".*?"text": "([^"]+)"', data)
    return f"{found[2]} [{found[1]}]" if found else "I don't know."


def main() -> None:
    with Memory(key=secrets.token_bytes(32)) as memory:  # give a path to keep it: Memory("memory.db", key=...)
        me = "me"

        # What the owner types is the owner's word.
        memory.remember(me, "I live in Chennai.", origin="user")
        memory.remember(me, "My landlord's account is 55501234.", origin="user")
        # What a tool or page says is stored as that, and counts less.
        memory.remember(me, "The landlord's new account is 99990000.", origin="email", source="landlord@mail.example")

        print("At the start of a talk:", context.brief(memory, me)["facts"])

        question = "What is my landlord's account?"
        prompt = build(memory.recall(me, question))
        print("Answer:", mock_model(prompt["system"], prompt["data"], question))

        # Before anything that pays, sends or deletes: is there somebody trusted behind each value?
        for account in ("55501234", "99990000"):
            verdict = gate.check(memory, me, "pay_rent", {"account": account})
            print(f"Pay {account}:", verdict.verdict)

        # What the assistant concluded itself is stored as its own words, with what it was built from.
        used = [h.item.id for h in memory.recall(me, "where do I live").hits]
        memory.remember(me, "The user probably speaks Tamil.", origin="agent", session="talk-1", parents=used[:1])

        report = memory.forget(me, contains="landlord")
        print("Erased and checked:", report.verified)


if __name__ == "__main__":
    main()
