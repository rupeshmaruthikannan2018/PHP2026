"""One file with which anybody can check a proven cause on their own machine.

It holds the recorded run, the evidence, and for a program also its folder as
it was. Checking repeats the run twice without any model: with the decisions as
they were it has to fail, with the one decision replaced it has to pass. With a
model of their own they can repeat the whole test as well.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
from importlib import metadata
from pathlib import Path

from .diagnose import Diagnosis, Settings, try_fix
from .program import Folder, Program
from .redact import Redactor
from .replay import BlockedTool, CheckError, Harness, ReplayDrift, replay
from .stats import wilson
from .trace import PASSED, VERSION, Run, describe

FORMAT = 1
MOST = 200_000_000  # bytes unpacked
KEPT = ("keep", "skip", "timeout", "readable", "pass_env", "irreversible", "ignore", "max_steps")

README = """# A failure of an AI agent, and proof of what caused it

{summary}

Install Faultline {version} or later, then run

    faultline verify {name}

It repeats the run without any model. The recorded decisions have to fail again, and the same run with
step {step} replaced has to pass. The program inside runs without network and can write only to a copy of its own folder.

With a model of your own, the whole test is repeated:

    faultline verify {name} --url ADDRESS --model NAME --max-calls 500

`bundle.json` holds the run, the evidence and the settings. `packages.txt` lists the Python packages that were
installed where it was made.{agent}
"""


class Leaks(ValueError):
    """The bundle would give away something private."""


class Said:
    """Stands in for the model: gives the decisions of a run that is already known."""
    name = "recorded decisions"

    def __init__(self, decisions: list[dict]):
        self.decisions = decisions

    def __call__(self, messages, **_) -> dict:
        at = sum(m.get("role") == "assistant" for m in messages)
        if at >= len(self.decisions):
            raise ReplayDrift("the agent asked for more decisions than were recorded")
        return self.decisions[at]


def _program(agent: Program) -> dict:
    return {"command": agent.command, "check": agent.verify, "name": agent.name, "services": [[words, port] for words, port in agent.services],
            "env": agent.env, **{k: sorted(v) if isinstance(v := getattr(agent, k), frozenset) else v for k in KEPT}}


def write(path: str | Path, run: Run, diagnosis: Diagnosis, harness: Harness, private: bool = False) -> dict[str, int]:
    """Returns how often something that looks private is inside, by kind. Refuses if there is any, unless ``private`` allows it."""
    proof = diagnosis.proof
    if proof is None:
        raise ValueError("only a proven cause can be bundled")
    body = {"format": FORMAT, "faultline": VERSION, "run": run.to_dict(), "diagnosis": diagnosis.to_dict(),
            "agent": _program(harness) if isinstance(harness, Program) else None}
    packages = "\n".join(sorted({f"{d.metadata['Name']}=={d.version}" for d in metadata.distributions() if d.metadata["Name"]})) + "\n"
    text, hide = json.dumps(body, ensure_ascii=False, indent=1), Redactor()
    hide.text(text)
    files: list[tuple[Path, str]] = []
    if isinstance(harness, Program):
        folder = Folder(harness._source(run.task), harness.skip)
        for at in sorted(folder.path.rglob("*")):
            if at.is_file() and not (at.is_symlink() and not os.path.realpath(at).startswith(str(folder.path))):
                files.append((at, f"files/{at.relative_to(folder.path).as_posix()}"))
                data = at.read_bytes()
                if len(data) < 1_000_000 and b"\0" not in data[:4096]:
                    hide.text(data.decode("utf-8", errors="replace"))
    found: dict[str, int] = {}
    for name in hide.known.values():
        kind = name[1:].split()[0]
        found[kind] = found.get(kind, 0) + 1
    if found and not private:
        raise Leaks("the bundle would hold what looks like " + ", ".join(f"{n} x {kind}" for kind, n in sorted(found.items())) +
                    ". A run without them could not be repeated. If the receiver may see them, add --private")
    old, new = describe(run.steps[proof.step].response), describe(proof.fix)
    summary = (f"The agent {run.agent or ''} failed: {run.reason or 'no reason given'}\n\nAt step {proof.step + 1} it did `{old}`. With `{new}` instead, "
               f"{proof.fixed_passes} of {proof.fixed_runs} replays succeed. Unchanged, {proof.kept_passes} of {proof.kept_runs} do.")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        out.writestr("bundle.json", text)
        out.writestr("packages.txt", packages)
        out.writestr("README.md", README.format(summary=summary, version=VERSION, name=Path(path).name, step=proof.step + 1, agent="" if body["agent"] else
                                                " The agent itself is written in Python and is not inside: give it with --harness module:name."))
        for at, name in files:
            out.write(at, name)
    return found


def _unpack(path: str | Path, folder: Path) -> dict:
    with zipfile.ZipFile(path) as box:
        items = [i for i in box.infolist() if not i.is_dir()]
        if sum(i.file_size for i in items) > MOST:
            raise ValueError("this bundle is too large")
        for item in items:
            target = (folder / item.filename).resolve()
            if not target.is_relative_to(folder.resolve()):
                raise ValueError(f"this bundle wants to write outside its own folder: {item.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with box.open(item) as source, open(target, "wb") as out:
                shutil.copyfileobj(io.BufferedReader(source), out)
            if (item.external_attr >> 16) & 0o100:
                target.chmod(0o755)
    body = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
    if body.get("format") != FORMAT:
        raise ValueError("this bundle was made by another version of Faultline")
    return body


def _here(words: list[str] | None) -> list[str] | None:
    """The same command on this machine: Python lives somewhere else on every one."""
    if words and not shutil.which(words[0]) and re.match(r"python[\d.]*(\.exe)?$", re.split(r"[\\/]", words[0])[-1]):
        return [sys.executable, *words[1:]]
    return words


def verify(path: str | Path, harness: Harness | None = None, model=None, settings: Settings | None = None) -> dict:
    """Repeat what a bundle claims. A program from a bundle is somebody else's code, so it is always kept apart."""
    with tempfile.TemporaryDirectory(prefix="faultline-", ignore_cleanup_errors=True) as top:
        body = _unpack(path, Path(top))
        run, diagnosis = Run.from_dict(body["run"]), Diagnosis.from_dict(body["diagnosis"])
        proof, agent = diagnosis.proof, body["agent"]
        if agent:
            (Path(top) / "files").mkdir(exist_ok=True)
            harness = Program("x", str(Path(top) / "files"), None, agent["name"], env=agent["env"], **{k: agent[k] for k in KEPT if k != "max_steps"})
            harness.command, harness.verify, harness.max_steps = _here(agent["command"]), _here(agent["check"]), agent["max_steps"]
            harness.services = [(_here(words), port) for words, port in agent["services"]]
        elif harness is None:
            raise ValueError("this agent is written in Python and is not in the bundle: give it with --harness module:name")
        out = {"step": proof.step + 1, "was": describe(run.steps[proof.step].response), "instead": describe(proof.fix), "fails_again": None, "passes_with_fix": None,
               "problem": "", "claimed": [proof.fixed_passes, proof.fixed_runs, proof.kept_passes, proof.kept_runs], "measured": None}
        try:
            again = replay(harness, run, Said([]), len(run.steps))
            out["fails_again"] = again.status == run.status and harness.same(again.reason, run.reason)
            decisions = [m for m in proof.repaired if m.get("role") == "assistant"]
            if decisions and not run.parallel:
                out["passes_with_fix"] = replay(harness, run, Said(decisions), proof.step, force=proof.fix).status == PASSED
            if model is not None:
                fresh = try_fix(harness, run, model, proof.step, proof.fix, settings)
                out["measured"] = {"with_it": [fresh.fixed_passes, fresh.fixed_runs], "without_it": [fresh.kept_passes, fresh.kept_runs],
                                   "likely_with": wilson(fresh.fixed_passes, fresh.fixed_runs), "p_value": fresh.p_value, "confirmed": fresh.confirmed}
        except (ReplayDrift, BlockedTool, CheckError) as err:
            out["problem"] = str(err)
        out["holds"] = not out["problem"] and bool(out["fails_again"]) and out["passes_with_fix"] is not False and (out["measured"] is None or out["measured"]["confirmed"])
        return out
