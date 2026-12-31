"""The ``second-memory`` command."""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
import threading
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import apps, bring, forgetting, gate, imports, links, llm, locked, upcoming, upkeep
from .ledger import load_key
from .memory import Memory, NotFound
from .pool import MemoryPool
from .server import Access, make_server, new_token
from .timeparse import to_epoch
from .trust import Origin


def _show(value: Any) -> None:
    print(json.dumps(value, indent=2, ensure_ascii=False))


def _load_embedder(folder: str) -> Any:
    """The small language model. Without it everything still works, with word rules in place of learned judgement."""
    if folder == "off":
        return None
    try:
        from .dense import SmallModel, download, present

        if not present(Path(folder)):
            print("Fetching the small language model once (about 80 MB) ...", file=sys.stderr, flush=True)
        return SmallModel(download(Path(folder)))
    except (ImportError, OSError, ValueError) as e:
        print(f"Going on without the small language model, so judging by word rules only: {e}", file=sys.stderr, flush=True)
        return None


def _password(ask: bool, again: bool = False) -> str | None:
    """From SECOND_PASSWORD or typed in, never from the command line, where other programs could see it."""
    given = os.environ.get("SECOND_PASSWORD")
    if given or not ask:
        return given or None
    typed = getpass.getpass("Password: ")
    if again and typed != getpass.getpass("The same password again: "):
        raise ValueError("the two passwords differ")
    return typed


def _encrypt(a: argparse.Namespace) -> None:
    if not a.per_user:
        files = [a.db]
    elif not (files := sorted(a.per_user.glob("*.db"))):
        raise ValueError(f"there are no files in {a.per_user}")
    password = _password(True, again=True) or ""
    for file in files:
        if a.per_user and not locked.is_plain(file):
            continue  # done in an earlier run that was stopped
        locked.encrypt(file, password)
    print("Encrypted. From now on give the password with --password or in SECOND_PASSWORD. Nobody can open the file without it.")


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="second-memory", description="Memory for AI agents that you can check, correct and erase.")
    home = Path(os.environ.get("SECOND_HOME", Path.home() / ".second_memory"))
    p.add_argument("--db", type=Path, default=home / "memory.db", help="database file (default: %(default)s)")
    p.add_argument("--key-file", type=Path, default=home / "key", help="signing key; keep it apart from backups of the database")
    p.add_argument("--password", action="store_true", help="ask for the password of an encrypted file (or set SECOND_PASSWORD)")
    p.add_argument("--space", default="me", help="whose memory to use (default: %(default)s)")
    p.add_argument("--model-folder", default=os.environ.get("SECOND_MODEL", str(home / "model")),
                   help="folder of the small language model, downloaded here if missing; 'off' uses word rules only")
    s = p.add_subparsers(dest="command", required=True)
    c = s.add_parser("add", help="remember a text")
    c.add_argument("text")
    c.add_argument("--origin", choices=[o.value for o in Origin], default="user")
    c.add_argument("--source", default="")
    c.add_argument("--at", help="when it was said, such as 2026-05-01")
    c.add_argument("--until", help="a date after which it erases itself")
    c = s.add_parser("teach", help="show what a note says: teach ID mechanic Ravi; without words it holds no fact")
    c.add_argument("id")
    c.add_argument("what", nargs="?", default="")
    c.add_argument("value", nargs="?", default="")
    c = s.add_parser("erase-on", help="let a memory erase itself on a date, or 'never'")
    c.add_argument("id")
    c.add_argument("date")
    c = s.add_parser("ask", help="find memories")
    c.add_argument("query")
    c.add_argument("--as-of", help="answer from what was true at this date")
    c.add_argument("--action", action="store_true", help="only memories trusted enough to act on")
    c = s.add_parser("history", help="every value a fact has had")
    c.add_argument("attribute")
    c.add_argument("--entity", default="user")
    s.add_parser("facts", help="current trusted facts")
    s.add_parser("waiting", help="memories held for your decision")
    for name in ("approve", "reject"):
        s.add_parser(name, help=f"{name} a held memory").add_argument("id")
    c = s.add_parser("forget", help="erase for good and check it is gone")
    c.add_argument("ids", nargs="*")
    c.add_argument("--attribute")
    c.add_argument("--entity")
    c.add_argument("--contains")
    c.add_argument("--source", help="take back everything from one source, such as web:example.com")
    c.add_argument("--everything", action="store_true")
    c = s.add_parser("forget-about", help="say in plain words what to forget; shows the sentences first")
    c.add_argument("request")
    c.add_argument("--yes", action="store_true", help="erase the sentences shown")
    c = s.add_parser("import", help="load memories exported from Mem0, Zep or Graphiti, or any JSON list of texts")
    c.add_argument("file", type=Path)
    c.add_argument("--origin", choices=[o.value for o in Origin if o is not Origin.USER], default="import",
                   help="how far to trust them (default: %(default)s)")
    s.add_parser("overview", help="what needs a look: disagreements, double notes, old facts, backups")
    c = s.add_parser("merge", help="keep the first of two notes that say the same")
    c.add_argument("keep")
    c.add_argument("drop")
    s.add_parser("receipts", help="why each action was allowed, questioned or refused")
    s.add_parser("check-receipt", help="was this receipt made here and left as it was").add_argument("file", type=Path)
    s.add_parser("calls", help="actions that wait for your approval")
    for name in ("allow", "refuse"):
        s.add_parser(name, help=f"{name} a waiting action").add_argument("id")
    s.add_parser("undo", help="take back a text you just added, and bring back what it replaced").add_argument("id")
    s.add_parser("vouch", help="say that memories someone else brought are true").add_argument("ids", nargs="+")
    s.add_parser("still-true", help="remove the outdated mark from a memory").add_argument("id")
    c = s.add_parser("rollback", help="return to how things stood after an event")
    c.add_argument("event", type=int)
    c = s.add_parser("encrypt", help="lock the database file with a password; stop other programs that use it first")
    c.add_argument("--per-user", type=Path, help="the folder of one file per space, instead of --db")
    c = s.add_parser("verify", help="check that nothing was changed from outside")
    c.add_argument("--head", help="a saved head, as seq:hash")
    s.add_parser("rebuild", help="recreate the tables from the signed ledger")
    c = s.add_parser("export", help="print everything in this space, or a part of it to give away")
    c.add_argument("--without", nargs="+", choices=apps.PRIVATE, help="private topics to leave out")
    c.add_argument("--since", help="first day to include, such as 2026-05-01")
    c.add_argument("--until", help="last day to include")
    c = s.add_parser("serve", help="start the page and the API")
    c.add_argument("--host", default="127.0.0.1")
    c.add_argument("--port", type=int, default=8765)
    c.add_argument("--tokens", type=Path, help='JSON file: {"token": {"space": "me", "role": "owner"}}')
    c.add_argument("--per-user", type=Path, help="folder for one database file per space, instead of --db")
    c = s.add_parser("mcp", help="serve MCP tools over standard input and output")
    c.add_argument("--app", default="", help="the connected app this is for; it sees only what you allow it")
    c = s.add_parser("coming", help="what your notes say is coming up")
    c.add_argument("--days", type=int, default=60)
    c.add_argument("--calendar", type=Path, help="write it as an .ics file that any calendar opens")
    c = s.add_parser("check-link", help="show what a link or a prompt would put into an assistant's memory")
    c.add_argument("text")
    c = s.add_parser("bring", help="move in from another AI: a text file with its list, conversations.json or the .zip")
    c.add_argument("file", type=Path)
    c.add_argument("--yes", action="store_true", help="store every line that is not marked")
    c.add_argument("--confirmed", action="store_true", help="you have read them and they are true")
    c = s.add_parser("app", help="connect an app, choose what it may see, or cut it off")
    c.add_argument("do", choices=("list", "add", "allow", "pause", "resume", "remove", "log"))
    c.add_argument("name", nargs="?", default="")
    c.add_argument("--sees", default=None, help="private topics it may see, such as health,family; the rest stays hidden")
    c.add_argument("--read-only", action="store_true")
    return p


def run(a: argparse.Namespace) -> int:
    if a.command == "encrypt":
        _encrypt(a)
        return 0
    a.secret = _password(a.password)
    with Memory(a.db, key_file=a.key_file, embedder=_load_embedder(a.model_folder), password=a.secret) as m:
        while m.index_missing():  # what was stored without the model, or with an earlier one
            pass
        m.expire()
        if a.command == "add":
            result = m.remember(a.space, a.text, origin=a.origin, source=a.source, at=a.at)
            if a.until and result.id:
                m.erase_on(a.space, result.id, a.until)
            _show(asdict(result))
            return 0 if result.status != "rejected" else 1
        if a.command == "ask":
            _show(m.recall(a.space, a.query, as_of=a.as_of, purpose="action" if a.action else "answer").to_dict())
        elif a.command == "teach":
            _show(m.teach(a.space, a.id, a.what, a.value).to_dict())
        elif a.command == "erase-on":
            _show(m.erase_on(a.space, a.id, None if a.date == "never" else a.date).to_dict())
        elif a.command == "history":
            _show([i.to_dict() for i in m.history(a.space, a.entity, a.attribute)])
        elif a.command == "facts":
            _show(m.profile(a.space))
        elif a.command == "waiting":
            _show([i.to_dict() for s in ("quarantined", "contested") for i in m.items(a.space, status=s)])
        elif a.command in ("approve", "reject"):
            _show(m.review(a.space, a.id, a.command == "approve").to_dict())
        elif a.command == "forget":
            if not (a.ids or a.attribute or a.contains or a.source or a.everything):
                raise ValueError("say what to forget")
            report = m.forget(a.space, a.ids, entity=a.entity, attribute=a.attribute, contains=a.contains,
                              source=a.source, everything=a.everything)
            _show(asdict(report))
            return 0 if report.verified else 1
        elif a.command == "forget-about":
            found_plan = forgetting.plan(m, a.space, a.request, llm.from_env())
            _show(asdict(found_plan))
            if a.yes and found_plan.matches:
                report = m.cut(a.space, found_plan.cuts())
                _show(asdict(report))
                return 0 if report.verified else 1
        elif a.command == "import":
            _show(imports.load(m, a.space, json.loads(a.file.read_text()), origin=Origin(a.origin)))
        elif a.command == "overview":
            _show(upkeep.overview(m, a.space))
        elif a.command == "merge":
            _show(upkeep.merge(m, a.space, a.keep, a.drop))
        elif a.command == "receipts":
            _show(gate.receipts(m, a.space))
        elif a.command == "check-receipt":
            given = json.loads(a.file.read_text())
            genuine = m.check_receipt(given, "receipt") or m.check_receipt(given, "erase")
            _show({"genuine": genuine})
            return 0 if genuine else 1
        elif a.command == "calls":
            _show(gate.waiting(m, a.space))
        elif a.command in ("allow", "refuse"):
            gate.decide(m, a.space, a.id, a.command == "allow")
        elif a.command == "vouch":
            _show({"confirmed": m.vouch(a.space, a.ids)})
        elif a.command == "still-true":
            _show(m.still_true(a.space, a.id).to_dict())
        elif a.command == "undo":
            undone = m.undo(a.space, a.id)
            _show(asdict(undone))
            return 0 if undone.verified else 1
        elif a.command == "rollback":
            _show(m.rollback(a.space, a.event))
        elif a.command == "verify":
            head = None
            if a.head:
                seq, _, digest = a.head.partition(":")
                head = {"seq": int(seq), "hash": digest}
            found = m.verify(head)
            _show(asdict(found))
            return 0 if found.ok else 1
        elif a.command == "rebuild":
            m.rebuild()
            _show({"ok": m.verify().ok})
        elif a.command == "export":
            if a.without or a.since or a.until:
                copy, left = apps.part(m, a.space, without=a.without or (), since=to_epoch(a.since) if a.since else None,
                                       until=to_epoch(a.until) + 86400 if a.until else None)
                _show(copy)
                print(f"{left} left out. Read it before you give it away.", file=sys.stderr)
            else:
                _show(m.export(a.space))
        elif a.command == "serve":
            _serve(m, a)
        elif a.command == "mcp":
            from .mcp_server import make_mcp

            make_mcp(m, a.space, apps.by_name(m, a.space, a.app) if a.app else None).run("stdio")
        elif a.command == "coming":
            minutes = round((datetime.now().astimezone().utcoffset() or timedelta()).total_seconds() / 60)
            coming = upcoming.coming(m, a.space, days=a.days, minutes=minutes)
            if a.calendar:
                a.calendar.write_text(upcoming.calendar(coming, m.clock()), encoding="utf-8", newline="")
            _show(upcoming.as_dicts(coming))
        elif a.command == "check-link":
            prompts = links.check(m, a.text)
            _show([{**asdict(p), "bad": p.bad} for p in prompts])
            return 1 if any(p.bad for p in prompts) else 0
        elif a.command == "bring":
            raw = a.file.read_bytes()
            entries = [asdict(e) for e in (bring.preview(m, a.space, data=bring.unzip(raw)) if raw[:2] == b"PK"
                                           else bring.preview(m, a.space, text=raw.decode("utf-8-sig")))]
            _show(entries)
            if a.yes:
                _show(bring.keep(m, a.space, [e for e in entries if not e["held"]], a.file.name, confirmed=a.confirmed))
        elif a.command == "app":
            _app(m, a)
    return 0


def _app(m: Memory, a: argparse.Namespace) -> None:
    sees = None if a.sees is None else [t for t in a.sees.replace(" ", "").split(",") if t]
    if a.do == "list":
        _show(apps.listed(m, a.space))
        return
    if a.do == "add":
        app, key = apps.add(m, a.space, a.name, sees=sees or [], writes=not a.read_only)
        _show({**asdict(app), "key": key, "mcp": f'second-memory --db {a.db} --space {a.space} mcp --app "{app.name}"'})
        return
    app = apps.by_name(m, a.space, a.name)
    if a.do == "log":
        _show(apps.visits(m, a.space, app.id))
    elif a.do == "remove":
        apps.remove(m, a.space, app.id)
    elif a.do == "allow":
        _show(asdict(apps.change(m, a.space, app.id, sees=sees or [], writes=not a.read_only)))
    else:
        _show(asdict(apps.change(m, a.space, app.id, paused=a.do == "pause")))


def _serve(m: Memory, a: argparse.Namespace) -> None:
    if a.tokens:
        tokens = {t: Access(v["space"], v["role"]) for t, v in json.loads(a.tokens.read_text()).items()}
        if any(v.role not in ("owner", "agent") for v in tokens.values()):
            raise ValueError("a role must be 'owner' or 'agent'")
        link = ""
    else:
        token = os.environ.get("SECOND_TOKEN") or new_token()
        tokens = {token: Access(a.space, "owner")}
        link = f"/#token={token}"
    if m.mind:
        threading.Thread(target=m.mind.warm_up, daemon=True).start()
    pool = MemoryPool(a.per_user, key=load_key(a.key_file), embedder=m.embedder, password=a.secret) if a.per_user else None
    server = make_server(pool or m, tokens, a.host, a.port, llm.from_env())
    print(f"Open http://{a.host}:{server.server_address[1]}{link}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if pool:
            pool.close()


def main(argv: list[str] | None = None) -> int:
    try:
        code = run(parser().parse_args(argv))
        sys.stdout.flush()
        return code
    except NotFound as e:
        print(f"error: there is no memory {e.args[0]} in this space", file=sys.stderr)
    except BrokenPipeError:  # "second-memory export | head" closed its end; nothing went wrong
        os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
        return 0
    except FileNotFoundError as e:
        print(f"error: there is no file {e.filename}", file=sys.stderr)
    except (ValueError, PermissionError) as e:
        print(f"error: {e}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
