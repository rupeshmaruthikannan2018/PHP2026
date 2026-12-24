"""Run the Rego policies with the Open Policy Agent binary."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

POLICIES = Path(__file__).parent / "policies"


class OpaMissing(RuntimeError):
    pass


def binary() -> str:
    found = os.environ.get("TRIMGUARD_OPA") or shutil.which("opa")
    if not found:
        raise OpaMissing("The Open Policy Agent binary `opa` was not found. Install it from "
                         "https://www.openpolicyagent.org/docs/latest/#running-opa or set TRIMGUARD_OPA.")
    return found


def evaluate(query: str, data: dict, extra: list[Path] = ()) -> object:
    cmd = [binary(), "eval", "--format=json", "--stdin-input", "--data", str(POLICIES)]
    for e in extra:
        cmd += ["--data", str(e)]
    run = subprocess.run([*cmd, query], input=json.dumps(data), capture_output=True, text=True, timeout=900)
    if run.returncode:
        raise RuntimeError(f"OPA failed: {(run.stderr or run.stdout).strip()[:800]}")
    result = json.loads(run.stdout).get("result")
    if not result:
        raise RuntimeError(f"OPA gave no answer to {query}")
    return result[0]["expressions"][0]["value"]
