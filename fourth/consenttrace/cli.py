"""Command line: python -m consenttrace <demo|serve|export|party>"""

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

from . import bundle, compliance, verify
from .demo_data import SCENARIOS
from .remote import run_party
from .scenario import CONTRACT_VERSION, NETWORK, Run


def build(folder, name, limit=None, separate=False, network=False):
    run = Run(folder, name, separate=separate)
    contract = run.coordinator.contract
    if contract and contract["version"] != CONTRACT_VERSION:
        run.close()  # made by an earlier ConsentTrace: keep it, and start a new one
        old = Path(folder) / f"{name}-old-{time.strftime('%Y%m%d-%H%M%S')}"
        (Path(folder) / name).rename(old)
        print(f"[{name}] the data of an earlier version was moved to {old}", flush=True)
        run = Run(folder, name, separate=separate)
    if run.ready:
        return run
    if run.coordinator.log:
        run.close()  # a half-finished set-up: start that scenario again
        shutil.rmtree(Path(folder) / name)
        run = Run(folder, name, separate=separate)
    started = time.time()
    print(f"[{name}] rows: {run.set_up(limit, NETWORK if network else None)}", flush=True)
    for p in run.providers:
        counts = p.summary(run.manager.latest()[1])["intake"]
        print(f"[{name}] {p.name}: {counts['admitted']} of {counts['received']} records let in")
    run.coordinator.train()
    run.coordinator.synthesise()
    release = run.coordinator.release()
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


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # older Windows consoles
    parser = argparse.ArgumentParser(prog="consenttrace")
    parser.add_argument("command", choices=["demo", "serve", "export", "party"])
    parser.add_argument("--data", default="workspace", help="folder for the parties' stores")
    parser.add_argument("--scenario", choices=list(SCENARIOS), default="health")
    parser.add_argument("--limit", type=int, help="use fewer people")
    parser.add_argument("--out", default="evidence")
    parser.add_argument("--network", action="store_true", help="train a small neural network")
    parser.add_argument("--one-process", action="store_true",
                        help="run every party inside one program")
    parser.add_argument("--open", action="store_true", help="open the dashboard in a browser")
    parser.add_argument("--port", type=int, default=8740)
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

    if args.command == "party":
        if not (args.kind and args.name and args.store and args.peers):
            parser.error("party needs --kind, --name, --store and --peers")
        return run_party(args)

    names = list(SCENARIOS) if args.command == "serve" else [args.scenario]
    runs = {}
    try:
        for name in names:
            runs[name] = build(args.data, name, args.limit, not args.one_process, args.network)
        run = runs[names[0]]
        if args.command == "serve":
            from .server import serve
            return serve(runs, args.port, args.open)
        if args.command == "demo":
            return demo(run, Path(args.out))
        print(f"wrote the evidence to {export(run, args.out)}")
        return 0
    finally:
        for run in runs.values():
            run.close()


if __name__ == "__main__":
    sys.exit(main())
