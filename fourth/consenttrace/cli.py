"""Command line: python -m consenttrace <serve|demo|export|new|template|add|language|backup|restore|rekey|keys|party>"""

import argparse
import getpass
import json
import os
import shutil
import sys
import time
from pathlib import Path

from . import backup, bundle, compliance, guess, languages, project, settings, setup, verify
from .coordinator import Offline, TrainingError
from .demo_data import EXAMPLES, SCENARIOS
from .provider import Provider
from .remote import run_party
from .scenario import CONTRACT_VERSION, NETWORK, NotPossible, Run, our_keys
from .store import PASSWORD, SHORTEST, Hold, InUse, Locked, Store


HOW = "start.bat" if os.name == "nt" else "python -m consenttrace"  # what people type here


def build(folder, name, limit=None, separate=False, network=False, progress=None, parties=None):
    """Open a project, and train it if that was not done yet. `progress(stage, share)` hears how far it is."""
    progress = progress or (lambda stage, share: None)
    run = Run(folder, name, separate=separate, parties=parties)
    contract = run.coordinator.contract
    if contract and contract["version"] != CONTRACT_VERSION:
        run.close()  # made by an earlier ConsentTrace: keep it, and start a new one
        old = Path(folder) / f"{name}-old-{time.strftime('%Y%m%d-%H%M%S')}"
        (Path(folder) / name).rename(old)
        print(f"[{name}] the data of an earlier version was moved to {old}", flush=True)
        run = Run(folder, name, separate=separate, parties=parties)
    if run.ready:
        try:
            run.check_project()
        except NotPossible:
            run.close()
            raise
        try:
            run.recover()
        except (Offline, TrainingError) as error:  # tried again every minute while the dashboard runs
            print(f"[{name}] still to finish: {error}", flush=True)
        return run
    if run.coordinator.log:
        run.close()  # a half-finished set-up: start that scenario again
        shutil.rmtree(Path(folder) / name)
        run = Run(folder, name, separate=separate, parties=parties)
    started = time.time()
    try:
        print(f"[{name}] rows: {run.set_up(limit, NETWORK if network else None)}", flush=True)
        for p in run.providers:
            counts = p.summary(run.manager.latest()[1])["intake"]
            print(f"[{name}] {p.name}: {counts['admitted']} of {counts['received']} records let in")
        parts = run.coordinator.contract["training"]["shards"]
        run.coordinator.train(lambda part, step, steps: progress(
            f"Training part {part + 1} of {parts}", (part * steps + step) / (parts * steps)))
        progress("The auditor redoes every step", 1)
        run.coordinator.synthesise()
        release = run.coordinator.release()
    except BaseException:
        run.close()
        raise
    print(f"[{name}] released in {time.time() - started:.1f}s: AUC {release['auc']}, "
          f"epsilon {release['epsilon']:.2f}", flush=True)
    return run


def export(run, out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    bundle.write(out / "audit.json.gz", bundle.audit_bundle(run))
    bundle.write(out / "trust.json", bundle.trust_file(run))
    (out / "compliance.md").write_text(compliance.markdown(run), encoding="utf-8")
    return out


def demo(run, out):
    def check():
        export(run, out)
        return verify.main([str(out / "audit.json.gz"), "--trust", str(out / "trust.json")])

    print("\n--- An auditor checks the evidence ---")
    check()
    provider = run.providers[0]
    entry = run.coordinator.lineage()[0][5]
    unit = provider.evidence([bundle.step_key(entry)])["leaves"]["0"]
    print("\n--- One person withdraws, and the trainer does nothing. The check fails ---")
    run.manager.revoke([unit["consentId"]])
    check()
    print("\n--- The trainer takes the touched parts out of use. The rest keeps serving ---")
    run.coordinator.react()
    check()
    print("\n--- The touched part is rebuilt without that person ---")
    print(json.dumps(run.coordinator.remediate()))
    return check()


def write_example(args, parser):
    if args.command == "new":
        ask = input if sys.stdin.isatty() else None
        path, spec, left, copied = guess.write(args.code, args.out or "my-project", args.label, args.by, ask)
        print(f"\nwrote {path}\n  outcome: {spec['label']['name']}, "
              f"counted as yes when it is {spec['label'].get('yes', 1)}\n  used to learn: "
              f"{', '.join(f['name'] for f in spec['features'])}")
        used = {spec["columns"].get(f["name"], f["name"]) for f in [*spec["features"], spec["label"]]}
        private = [n for n in project.read_table(args.code[0])[0] if n not in used and n not in dict(left)]
        print(f"  not learned from: {', '.join(private) or 'nothing'}")
        for name, why in left:
            print(f"  left out: {name}, because {why}")
        if copied:
            print("  the rows were copied into one file per organisation. Protect that folder like the original")
        print("\nThis is a guess. Open the file and check it: put in the notice people really saw, take min and max "
              "from general knowledge, and remove fields you do not need. Then set \"checked\" to true and run:\n"
              f"  {HOW} serve --project {path.parent} --open\n"
              "The setup page in the browser does all of this without a file to edit. To use it, start without any options "
              "and choose “Use your own data”")
        return 0
    if args.command == "template":
        folder = project.template(args.out or "my-project")
        print(f"wrote an example with made-up people to {folder}. Change it, then run:\n"
              f"  {HOW} serve --project {folder} --open")
        return 0
    if not args.code:
        parser.error("language needs a code, for example: language te")
    out = Path(args.out or languages.FOLDER / f"{args.code}.json.todo")
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "x", encoding="utf-8") as f:
        json.dump(languages.blank(args.code), f, indent=1, ensure_ascii=False)
    print(f"wrote {out}. Translate the texts, keep the words in braces, then save it as "
          f"{args.code}.json in {languages.FOLDER}")
    return 0


def open_saved(data):
    """The projects somebody set up in the browser. One that was never finished is cleared away."""
    names = []
    for file in setup.saved(data):
        store = file.parent / "consumer.db"
        names.append(project.load(file))
        if not store.is_file():
            shutil.rmtree(file.parent)
            del SCENARIOS[names.pop()]
    return names


def unlock(args, names):
    """Ask for the password if the data is locked, or is to be locked from now on."""
    if os.environ.get(PASSWORD):
        return
    found = [Path(args.data) / n / "consumer.db" for n in names]
    locked = False
    for path in [p for p in found if p.is_file()]:
        try:
            Store(path, "").close()
        except Locked:
            locked = True
    if locked:
        os.environ[PASSWORD] = getpass.getpass("Password for this data: ")
    elif args.lock:
        given = getpass.getpass(f"Choose a password, at least {SHORTEST} characters: ")
        if getpass.getpass("Again: ") != given:
            raise Locked("the two passwords differ")
        os.environ[PASSWORD] = given


def keep_safe(args):
    def password(again=False):
        given = os.environ.get("CONSENTTRACE_PASSWORD") or getpass.getpass("Password for the backup: ")
        if again and "CONSENTTRACE_PASSWORD" not in os.environ and getpass.getpass("Again: ") != given:
            raise backup.BackupError("the two passwords differ")
        return given

    if args.command == "restore":
        names, at = backup.restore(args.code, args.data, password())
        if args.withdrawals:
            if len(names) != 1:
                raise backup.BackupError("--withdrawals fits a backup of one project. Put the other lists next to the projects yourself")
            shutil.copyfile(args.withdrawals, Path(args.data) / f"{names[0]}.withdrawals.json")
        when = time.strftime("%d-%m-%Y %H:%M", time.localtime(at))
        print(f"restored {', '.join(names)} as of {when}. Withdrawals, corrections and requests made after "
              "that are NOT in it. The project stays on hold until you confirm on the dashboard that its later withdrawals are in. "
              "A copy of NAME.withdrawals.json from the old data folder brings them in by itself")
        return 0
    names = sorted(p.parent.name for p in Path(args.data).glob("*/consumer.db"))
    out = args.out or f"consenttrace-{time.strftime('%Y%m%d-%H%M%S')}.backup"
    print(f"saved {', '.join(backup.save(args.data, names, out, password(True)))} to {out}. Without the "
          "password nobody can open it, and that includes you")
    return 0


def rekey(args):
    """New keys for data at rest. Safe to repeat: a file that already has the new password is left as it is."""
    def ask(name, text):
        return os.environ[name] if name in os.environ else getpass.getpass(text)

    files = sorted(Path(args.data).glob("*/*.db"))
    if not files:
        raise FileNotFoundError(f"there is no data in {args.data}")
    holds, changed = [], 0
    try:
        for folder in sorted({f.parent for f in files}):
            holds.append(Hold(folder.parent / f"{folder.name}.lock"))  # refuse while a program uses it
        if args.lock:
            old, new = ask(PASSWORD, "Old password (empty if there is none): "), ask("CONSENTTRACE_NEW_LOCK", "New password: ")
            if "CONSENTTRACE_NEW_LOCK" not in os.environ and getpass.getpass("Again: ") != new:
                raise Locked("the two passwords differ")
            for file in files:
                try:
                    store = Store(file, new)  # a file without a password is locked by this
                except Locked:
                    store = Store(file, old)
                    store.relock(new)
                store.close()
        else:
            new = os.environ.get(PASSWORD)
            if new is None and _is_locked(files):
                new = getpass.getpass("Password for this data: ")
        for file in files:
            store = Store(file, new or "")
            if "wrap" in store.get("meta", "keys", {}):
                changed += Provider(file.stem, store).new_wrap_key()
            store.close()
    finally:
        for hold in holds:
            hold.release()
    print(f"{changed} records have new keys" + (", and all files open with the new password only" if args.lock else ""))
    print("Old backups still open with their own password, and hold the old keys")
    return 0


def _is_locked(files):
    for file in files:
        try:
            Store(file, "").close()
        except Locked:
            return True
    return False


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # older Windows consoles
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) == 1 and (Path(argv[0]).is_dir() or argv[0].endswith("project.json")):
        argv = ["serve", "--open", "--project", argv[0]]  # a folder dropped on start.bat
    dropped = argv if argv and all(a.lower().endswith(".csv") for a in argv) else []
    if dropped:
        argv = ["serve", "--open"]  # data files dropped on start.bat: look at them in the browser
    elif argv and argv[0].lower().endswith(".csv"):
        argv = ["new", *argv]
    parser = argparse.ArgumentParser(prog="consenttrace")
    parser.add_argument("command", choices=["serve", "demo", "export", "new", "template", "add", "language", "backup",
                                            "restore", "rekey", "keys", "party"])
    parser.add_argument("code", nargs="*", help="for new: your CSV files. For language: its letters. "
                        "For add: the new CSV file. For restore: the backup")
    parser.add_argument("--label", help="for new: the column with the outcome to predict")
    parser.add_argument("--by", help="for new, with one file: the column that names the organisation")
    parser.add_argument("--data", default="workspace", help="folder for the parties' stores")
    parser.add_argument("--scenario", choices=list(SCENARIOS), default=next(iter(SCENARIOS)))
    parser.add_argument("--project", help="folder with your own project.json and data files")
    parser.add_argument("--limit", type=int, help="use fewer people")
    parser.add_argument("--out", help="where to write")
    parser.add_argument("--network", action="store_true", help="train a small neural network")
    parser.add_argument("--one-process", action="store_true",
                        help="run every party inside one program")
    parser.add_argument("--open", action="store_true", help="open the dashboard in a browser")
    parser.add_argument("--lock", action="store_true", help="encrypt all stored data with a password. For rekey: change that password")
    parser.add_argument("--port", type=int, default=8740)
    parser.add_argument("--provider", help="for add: whose file it is")
    parser.add_argument("--withdrawals", help="for restore: the NAME.withdrawals.json kept next to the project")
    parser.add_argument("--parties", help="a JSON file with the address and key of each party on another computer")
    parser.add_argument("--public", help="for serve: the https address that other people use")
    party = parser.add_argument_group("party", "run one provider, the consent manager or the auditor alone")
    party.add_argument("--kind", choices=["provider", "manager", "auditor"])
    party.add_argument("--name")
    party.add_argument("--store")
    party.add_argument("--peers", help="JSON file: the public key allowed for each role")
    party.add_argument("--providers", help="for an auditor, a JSON file of the providers' addresses")
    party.add_argument("--host", default="127.0.0.1")
    party.add_argument("--cert")
    party.add_argument("--key")
    party.add_argument("--follow-parent", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.command == "new":
        if not args.code:
            parser.error("new needs your CSV files")
    elif len(args.code) > 1:
        parser.error(f"unexpected: {' '.join(args.code[1:])}")
    else:
        args.code = args.code[0] if args.code else None

    if args.command == "party":
        if not (args.kind and args.name and args.store and args.peers):
            parser.error("party needs --kind, --name, --store and --peers")
        try:
            return run_party(args)
        except Locked as error:
            print(f"Stopped: {error}", file=sys.stderr)
            return 2

    if args.project and args.command == "demo":
        parser.error("demo withdraws somebody's consent, so it does not run on your own data")

    if args.command == "add" and not (args.project and args.provider and args.code):
        parser.error("add needs --project, --provider and a CSV file")
    if args.command == "restore" and not args.code:
        parser.error("restore needs the backup file")

    runs = {}
    try:
        if args.command in ("backup", "restore"):
            return keep_safe(args)
        if args.command == "rekey":
            return rekey(args)
        if args.command in ("new", "template", "language"):
            return write_example(args, parser)
        languages.load_all()
        own = args.project and project.load(args.project)
        earlier = open_saved(args.data) if args.command == "serve" and not own else []
        names = [own] if own else [*earlier, *([] if dropped else EXAMPLES)] if args.command == "serve" else [args.scenario]
        unlock(args, names)

        if args.command == "keys":
            print(json.dumps(our_keys(args.data, names[0]), indent=2))
            return 0
        parties = json.loads(Path(args.parties).read_text(encoding="utf-8")) if args.parties else None

        def make(name, progress=None):
            return build(args.data, name, args.limit, not args.one_process, args.network, progress, parties)

        # What still has to be trained is done while the browser shows how far it is.
        later = [n for n in names if args.open and not (Path(args.data) / n / "consumer.db").is_file()]
        for name in [n for n in names if n not in later]:
            try:
                runs[name] = make(name)
            except project.ProjectError as error:
                if name not in earlier:
                    raise
                # Its files were only in memory, so a set-up that was cut short cannot go on.
                shutil.rmtree(Path(args.data) / name, ignore_errors=True)
                print(f"[{name}] was never finished ({error}). Please set it up again in the browser", flush=True)
        if args.command == "serve":
            from .server import serve
            work = setup.Setup(runs, args.data, make, [setup.upload(f) for f in dropped])
            if later:
                work.start(later)
            return serve(runs, args.port, args.open, setup=work, host=args.host, public=args.public,
                         cert=args.cert, key=args.key)
        run = runs[names[0]]
        if args.command == "add":
            taken, refused = run.add_people(args.provider, args.code)
            print(f"{taken} people let in, {refused} refused. They count from the next training: "
                  "open the dashboard and choose “Train again with them”")
            return 0
        if args.command == "demo":
            return demo(run, Path(args.out or "evidence"))
        print(f"wrote the evidence to {export(run, args.out or 'evidence')}")
        return 0
    except (project.ProjectError, settings.SettingError, languages.LanguageError, NotPossible, InUse, Locked, backup.BackupError,
            FileExistsError, FileNotFoundError) as error:
        print(f"Stopped: {error}", file=sys.stderr)
        return 2
    finally:
        for run in runs.values():
            run.close()


if __name__ == "__main__":
    sys.exit(main())
