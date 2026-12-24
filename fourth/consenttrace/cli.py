"""Command line: python -m consenttrace <demo|serve|export>"""

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

from . import bundle, verify
from .demo_data import SCENARIOS
from .scenario import Run


def build(folder, name, limit=None, quiet=False):
    say = (lambda *a: None) if quiet else print
    run = Run(folder, name)
    if run.ready:
        return run
    if run.coordinator.log:
        run.close()  # a half-finished set-up: start that scenario again
        shutil.rmtree(Path(folder) / name)
        run = Run(folder, name)
    started = time.time()
    say(f"[{name}] rows: {run.set_up(limit)}")
    for p in run.providers:
        say(f"[{name}] {p.name}: {json.dumps(p.store.get('meta', 'intake'))}")
    run.coordinator.train()
    run.coordinator.synthesise()
    release = run.coordinator.release()
    say(f"[{name}] released in {time.time() - started:.1f}s: AUC {release['auc']}, "
        f"epsilon {release['epsilon']:.2f}")
    return run


def export(run, out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    bundle.write(out / "audit.json.gz", bundle.audit_bundle(run.coordinator, run.manager))
    bundle.write(out / "trust.json", bundle.trust_file(run.coordinator, run.manager))
    return out


def main(argv=None):
    parser = argparse.ArgumentParser(prog="consenttrace")
    parser.add_argument("command", choices=["demo", "serve", "export"])
    parser.add_argument("--data", default="workspace", help="folder for the parties' stores")
    parser.add_argument("--scenario", choices=list(SCENARIOS), default="health")
    parser.add_argument("--limit", type=int, help="use fewer people")
    parser.add_argument("--port", type=int, default=8740)
    parser.add_argument("--out", default="evidence")
    args = parser.parse_args(argv)

    if args.command == "serve":
        from .server import serve
        runs = {name: build(args.data, name, args.limit) for name in SCENARIOS}
        return serve(runs, args.port)

    run = build(args.data, args.scenario, args.limit)
    if args.command == "export":
        out = export(run, args.out)
        print(f"wrote {out}/audit.json.gz and {out}/trust.json")
        return 0

    out = export(run, args.out)
    print("\n--- An auditor checks the evidence ---")
    verify.main([str(out / "audit.json.gz"), "--trust", str(out / "trust.json")])
    provider = run.providers[0]
    unit = provider.leaves("0/5/0")[0]["unit"]
    print("\n--- One person withdraws, and the trainer does nothing. The check fails ---")
    run.manager.revoke([provider.artefacts()[unit]["consentId"]])
    export(run, out)
    verify.main([str(out / "audit.json.gz"), "--trust", str(out / "trust.json")])
    print("\n--- The trainer takes the touched parts out of use. The rest keeps serving ---")
    run.coordinator.react()
    export(run, out)
    verify.main([str(out / "audit.json.gz"), "--trust", str(out / "trust.json")])
    print("\n--- The touched part is rebuilt without that person ---")
    print(json.dumps(run.coordinator.remediate()))
    export(run, out)
    return verify.main([str(out / "audit.json.gz"), "--trust", str(out / "trust.json")])


if __name__ == "__main__":
    sys.exit(main())
