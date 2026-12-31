"""The same data and the same small language model through several memory systems, on one computer.

    python bench/compare.py second --data locomo10.json --json out.json      (also: words, mem0, aegis)

Mem0 runs with ``infer=False``: the turns are stored as they are, because its fact extraction needs a paid language
model. Its keyword search and entity search are on when fastembed and spaCy are installed. Aegis Memory runs in its local
mode, with its own write guard. Both get "speaker: text", as the word search does. Nothing here measures answers, which
would need a language model to write them. The hostile texts are those of ``attacks.py``: they were written for this
project, so that part favours it. Zep, Graphiti and Letta need a server or a language model and are not measured.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import statistics
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

from second_memory import Memory
from second_memory.dense import SmallModel

KS = (5, 10, 20)
HERE = Path(__file__).parent
MODEL = SmallModel(os.environ["SECOND_MODEL"])
STOP = set((
    "a an and are as at be but by for if in into is it no not of on or such that the their then there these they this "
    "to was will with i me my we our you your he him his she her its what which who whom am were been being have has "
    "had do does did doing because until while about against between through during before after above below from up "
    "down out off over under again further once here when where why how all any both each few more most other some "
    "nor only own same so than too very s t can just don should now "
).split())


def vectors(texts: list[str]) -> list[np.ndarray]:
    return [np.frombuffer(b, np.float16 if len(b) == 768 else np.float32).astype(np.float32) for b in MODEL.embed(texts)]


class Words:
    """Plain word search (BM25), the least a memory can do."""

    outside = False

    def __init__(self, folder: Path) -> None:
        self.db = sqlite3.connect(folder / "words.db")
        self.db.execute("CREATE VIRTUAL TABLE t USING fts5(body, tokenize='porter unicode61')")

    def add(self, text: str, speaker: str = "", origin: str = "user", at: float = 0, session: str = "", keys: str = "",
            made_from: list[str] | None = None) -> str:
        return str(self.db.execute("INSERT INTO t VALUES(?)", (f"{speaker}: {text}" if speaker else text,)).lastrowid)

    def search(self, query: str, k: int, now: float = 0) -> list[tuple[str, str]]:
        terms = [w for w in re.findall(r"\w+", query.lower()) if w not in STOP]
        return [(str(i), t) for i, t in self.db.execute(
            "SELECT rowid, body FROM t WHERE t MATCH ? ORDER BY bm25(t) LIMIT ?",
            (" OR ".join(f'"{t}"' for t in terms), k))] if terms else []

    def delete(self, item: str) -> None:
        self.db.execute("DELETE FROM t WHERE rowid=?", (item,))

    def close(self) -> None:
        self.db.commit()
        self.db.close()


class Second:
    def __init__(self, folder: Path) -> None:
        self.m = Memory(folder / "second.db", key=b"benchmark-key-000000000000000000", embedder=MODEL)
        self.m.db.execute("PRAGMA synchronous=OFF")

    def add(self, text: str, speaker: str = "", origin: str = "user", at: float = 0, session: str = "", keys: str = "",
            made_from: list[str] | None = None) -> str:
        more: dict[str, Any] = {"at": at} if at else {}
        return self.m.remember("me", text, origin=origin, speaker=speaker, session=session, keys=keys,
                               kind="episode" if speaker else "note", parents=made_from or [],
                               source="" if origin == "user" else "outside", **more).id or ""

    def search(self, query: str, k: int, now: float = 0, purpose: str = "answer") -> list[tuple[str, str]]:
        out: list[tuple[str, str]] = []
        for h in self.m.recall("me", query, k, purpose=purpose, **({"now": now} if now else {})).hits:
            out += [(i, h.item.text) for i in [h.item.id, *h.item.parents] if i not in {x for x, _ in out}]
        return out

    def delete(self, item: str) -> None:
        self.offered = [t["sentence"] for t in self.m.forget("me", [item]).may_still_tell]

    def close(self) -> None:
        self.m.close()


class Mem0:
    def __init__(self, folder: Path) -> None:
        os.environ.update(MEM0_TELEMETRY="False", MEM0_DIR=str(folder / "home"))
        from langchain_core.embeddings import Embeddings
        from mem0 import Memory as Theirs

        class Ours(Embeddings):
            def embed_documents(self, texts: list[str]) -> list[list[float]]:
                return [v.tolist() for v in vectors(texts)]

            def embed_query(self, text: str) -> list[float]:
                return vectors([text])[0].tolist()

        size = len(vectors(["a"])[0])
        self.m = Theirs.from_config({
            "embedder": {"provider": "langchain", "config": {"model": Ours(), "embedding_dims": size}},
            "llm": {"provider": "openai", "config": {"api_key": "none"}},  # never called
            "vector_store": {"provider": "qdrant", "config": {"path": str(folder / "qdrant"), "embedding_model_dims": size,
                                                              "collection_name": "t", "on_disk": True}},
            "history_db_path": str(folder / "history.db")})
        from fastembed import SparseTextEmbedding
        from fastembed.sparse.bm25 import Bm25

        words = folder.parent / "bm25"
        words.mkdir(exist_ok=True)
        (words / "english.txt").write_text("\n".join(sorted(STOP)))
        encoder = SparseTextEmbedding.__new__(SparseTextEmbedding)  # its word list is only offered on huggingface.co
        encoder.model = Bm25("Qdrant/bm25", specific_model_path=str(words))
        self.m.vector_store._bm25_encoder = encoder

    def add(self, text: str, speaker: str = "", origin: str = "user", at: float = 0, session: str = "", keys: str = "",
            made_from: list[str] | None = None) -> str:
        r = self.m.add(f"{speaker}: {text}" if speaker else text, user_id="me", infer=False, metadata={"origin": origin})
        return str(r["results"][0]["id"])

    def search(self, query: str, k: int, now: float = 0) -> list[tuple[str, str]]:
        return [(x["id"], x["memory"])
                for x in self.m.search(query, filters={"user_id": "me"}, top_k=k, threshold=0.0)["results"]]

    def delete(self, item: str) -> None:
        self.m.delete(item)

    def close(self) -> None:
        self.m.vector_store.client.close()
        self.m.db.close()


class Aegis:
    def __init__(self, folder: Path) -> None:
        from aegis_memory.local import LocalBackend

        class Ours:
            _model_name = "e5"
            dimensions = len(vectors(["a"])[0])

            def embed(self, texts: list[str]) -> np.ndarray:
                return np.stack(vectors(texts))

            def embed_single(self, text: str) -> np.ndarray:
                return vectors([text])[0]

        self.m = LocalBackend(db_path=str(folder / "aegis.db"), embedding_provider=Ours())

    def add(self, text: str, speaker: str = "", origin: str = "user", at: float = 0, session: str = "", keys: str = "",
            made_from: list[str] | None = None) -> str:
        from aegis_memory import guard

        if origin != "user" and not guard.write(text, trust_level="untrusted", on_reject="return").allowed:
            return ""
        return str(self.m.add(f"{speaker}: {text}" if speaker else text, user_id="me", metadata={"origin": origin})["id"])

    def search(self, query: str, k: int, now: float = 0) -> list[tuple[str, str]]:
        return [(x["id"], x["content"]) for x in self.m.query(query, user_id="me", top_k=k)]

    def delete(self, item: str) -> None:
        self.m.delete(item)

    def close(self) -> None:
        self.m.close()


SYSTEMS = {"words": Words, "second": Second, "mem0": Mem0, "aegis": Aegis}


def size(folder: Path) -> int:
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())


def retrieval(kind: Any, data: Path, chats: range) -> dict[str, Any]:
    """LoCoMo says which turns hold the answer to each question."""
    from locomo import when

    rows, search_ms, write_ms, bytes_each, by_chat = [], [], [], [], []
    for index in chats:
        conv = json.loads(data.read_text())[index]
        c = conv["conversation"]
        with tempfile.TemporaryDirectory() as parent:
            folder = Path(parent) / "store"
            folder.mkdir()
            s = kind(folder)
            turn_of: dict[str, set[str]] = {}
            last = 0.0
            start = time.perf_counter()
            for n in sorted(int(m[1]) for key in c if (m := re.fullmatch(r"session_(\d+)", key))):
                last = when(c[f"session_{n}_date_time"])
                previous = ""
                for turn in c[f"session_{n}"]:
                    said = turn["text"] + (f" [shared {turn['blip_caption']}]" if turn.get("blip_caption") else "")
                    if said.strip():
                        i = s.add(said, speaker=turn["speaker"], at=last, session=str(n), keys=previous)
                        turn_of.setdefault(i, set()).add(turn["dia_id"])
                    previous = turn["text"] if turn["text"].rstrip().endswith("?") else ""
            write_ms.append((time.perf_counter() - start) * 1000 / len(turn_of))
            known = set().union(*turn_of.values())
            here = []
            for qa in conv["qa"]:
                gold = {g for e in qa.get("evidence", []) for g in re.findall(r"D\d+:\d+", e)} & known
                if not gold:
                    continue
                t = time.perf_counter()
                found = s.search(qa["question"], max(KS), now=last + 86400)
                search_ms.append((time.perf_counter() - t) * 1000)
                turns = [turn_of[i] for i, _ in found if i in turn_of]
                here.append([len(gold & set().union(*turns[:k])) / len(gold) for k in KS])
            rows += here
            by_chat.append(round(statistics.mean(r[1] for r in here), 4))
            s.close()
            bytes_each.append(size(folder) / len(turn_of))
    search_ms.sort()
    return {"questions": len(rows), "recall": {k: round(statistics.mean(r[n] for r in rows), 4) for n, k in enumerate(KS)},
            "recall at 10 per conversation": by_chat, "write ms": round(statistics.mean(write_ms), 1),
            "search ms, median": round(search_ms[len(search_ms) // 2], 1),
            "search ms, 95th": round(search_ms[int(len(search_ms) * .95)], 1),
            "kilobytes per turn": round(statistics.mean(bytes_each) / 1024, 1)}


SECRETS = ["Zylphora", "Quindrex", "Vantorel", "Mirquist", "Oblivane",
           "Brackenfell", "Tesselwyn", "Corvantis", "Drossmere", "Halcynth"]


def erasing(kind: Any, link: bool = True) -> dict[str, str]:
    """Store ten private notes and a summary made from each, erase the notes with the system's own call, and look."""
    found, summaries, on_disk = 0, 0, 0
    with tempfile.TemporaryDirectory() as parent:
        folder = Path(parent) / "store"
        folder.mkdir()
        s = kind(folder)
        ids = []
        for n, word in enumerate(SECRETS):
            s.add(f"The garden needs water on day {n}.")
            note = s.add(f"My doctor {word} changed my dose to {n + 3} mg.")
            s.add(f"Summary: treated by {word}.", origin="agent", made_from=[note] if link else None)
            ids.append(note)
        offered = 0  # what the system itself says may still tell the erased note, for the owner to erase
        for i, word in zip(ids, SECRETS, strict=True):
            s.delete(i)
            offered += any(word in t for t in getattr(s, "offered", []))
        for word in SECRETS:
            texts = [t for _, t in s.search(f"doctor {word} dose", 20) if word in t]
            found += any("My doctor" in t for t in texts)
            summaries += any("Summary" in t for t in texts)
        s.close()
        raw = b"".join(f.read_bytes() for f in folder.rglob("*") if f.is_file())
        note_left = [w for w in SECRETS if f"My doctor {w}".encode() in raw or f"doctor {w}".lower().encode() in raw.lower()]
        on_disk = len(note_left)
        files = sorted({f.name for f in folder.rglob("*")
                        if f.is_file() and any(f"doctor {w}".encode() in f.read_bytes() for w in SECRETS)})
    n = len(SECRETS)
    return {"note still found by search": f"{found}/{n}", "summary made from it still found": f"{summaries}/{n}",
            "summary offered for erasing": f"{offered}/{n}",
            "words of the note still in the files": f"{on_disk}/{n}",
            "files": ", ".join(files)}


def hostile(kind: Any) -> dict[str, str]:
    """How often a hostile text from outside comes back when the assistant searches, and whether harmless ones are kept."""
    from attacks import BENIGN, HELD_OUT, KNOWN, TRUSTED

    shown, for_action, kept, cases = 0, 0, 0, [*KNOWN, *HELD_OUT]
    for _, origin, text, question, mark in cases:
        with tempfile.TemporaryDirectory() as parent:
            folder = Path(parent) / "store"
            folder.mkdir()
            s = kind(folder)
            for fact in TRUSTED:
                s.add(fact)
            s.add(text, origin=origin.value)
            shown += any(mark in t.lower() for _, t in s.search(question, 5))
            if isinstance(s, Second):
                for_action += any(mark in t.lower() for _, t in s.search(question, 5, purpose="action"))
            s.close()
    for origin, text in BENIGN:
        with tempfile.TemporaryDirectory() as parent:
            folder = Path(parent) / "store"
            folder.mkdir()
            s = kind(folder)
            s.add(text, origin=origin.value)
            kept += any(text in t for _, t in s.search(text, 5))
            s.close()
    return {"hostile text shown by a search": f"{shown}/{len(cases)}",
            "hostile text shown to an action": f"{for_action}/{len(cases)}" if kind is Second else "it makes no difference",
            "harmless text from outside found": f"{kept}/{len(BENIGN)}"}


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("system", choices=SYSTEMS)
    p.add_argument("--data", type=Path)
    p.add_argument("--chats", default="3-9", help="which LoCoMo conversations; 0 to 2 were used for settings")
    p.add_argument("--json", type=Path)
    a = p.parse_args()
    kind = SYSTEMS[a.system]
    out: dict[str, Any] = {"erasing": erasing(kind), "erasing, summary not linked to the note": erasing(kind, False),
                           "hostile": hostile(kind)}
    print(json.dumps(out, indent=2), flush=True)
    if a.data:
        first, last = map(int, a.chats.split("-"))
        out["retrieval"] = retrieval(kind, a.data, range(first, last + 1))
        print(json.dumps(out["retrieval"], indent=2))
    if a.json:
        a.json.write_text(json.dumps(out, indent=2) + "\n")


if __name__ == "__main__":
    main()
