"""Everything that makes the first run easy: find the files in a folder, a built-in example, setup, and what to do next."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import shlex
import shutil
import urllib.request
from datetime import date
from pathlib import Path

import yaml

from . import azure, gcp, live, logs, others, textfile, waits
from .tfmodel import ENDINGS

STALE_DAYS = 14
SKIP = {".git", ".terraform", "node_modules", ".venv", "venv", "__pycache__", "trimguard-out"}
OPA = "https://github.com/open-policy-agent/opa/releases/download/v1.23.3/"
OPA_FILES = {  # (system, processor): (file, SHA-256 as published beside it)
    ("Linux", "x86_64"): ("opa_linux_amd64_static", "eb9f15fa31dcef64b0becae753dbd3e27ec6fe7641748614d4ea7903af50bd1c"),
    ("Linux", "arm64"): ("opa_linux_arm64_static", "74ebcc877967025eefbf609436ae620470ddb6a504547d577b717c5610fc85c5"),
    ("Darwin", "x86_64"): ("opa_darwin_amd64", "dd9596c39197c7aed6d828c96e44dab7014897f0dc50de1cb2f9c62a7fb8198d"),
    ("Darwin", "arm64"): ("opa_darwin_arm64_static", "25bb390076004088c21f5f8ecf99ff75f3d7510a208217301d8d009bc7d384f1"),
    ("Windows", "x86_64"): ("opa_windows_amd64.exe", "1e437b6baad831479e3a87a269095cfd2886c1e0c2fe50b017137e25beee650e")}

WELCOME = """TrimGuard finds cloud permissions nobody uses and writes the change that removes them.

  trimguard --demo       try it now on a built-in example, no cloud account needed
  trimguard FOLDER       check your own code. Put your access logs in the same folder
  trimguard FOLDER --guard main
                         say what access your branch adds compared with main. Needs no logs
  trimguard --logs-help  how to get the logs out of AWS, Google Cloud, Azure and Kubernetes
  trimguard --setup      fetch the one extra program it needs (Open Policy Agent)
  trimguard --help       every option

Nothing in your files changes unless you add --apply."""

LOGS = {
    "aws": ("AWS", """The last 90 days, free in every account. Repeat it for each region you use:
    aws cloudtrail lookup-events --region us-east-1 --output json > logs/us-east-1.json
If you have a trail, copy its files instead. They go back further and can show work on files and tables:
    aws s3 cp --recursive s3://YOUR-TRAIL-BUCKET/AWSLogs logs/
    aws cloudtrail get-event-selectors --trail-name YOUR-TRAIL > trail.json
To compare the code with what the account really holds (optional):
    aws iam get-account-authorization-details > account.json"""),
    "gcp": ("Google Cloud", """Everything the project still keeps:
    gcloud logging read 'logName:cloudaudit.googleapis.com' --freshness=400d \\
        --format=json > logs/gcp.json
What the project really grants (optional):
    gcloud projects get-iam-policy PROJECT --format=json > policy.json"""),
    "azure": ("Azure", """The last 90 days:
    az monitor activity-log list --offset 90d --max-events 100000 > logs/azure.json
What the subscription really grants (optional):
    az role assignment list --all > assignments.json"""),
    "kubernetes": ("Kubernetes", """The API server writes an audit log when it has an audit policy. Copy both files:
    cp /var/log/kubernetes/audit.log logs/audit.log
On EKS, GKE and AKS the audit log is in the cloud's own log service and has to be switched on there.
What the cluster really holds (optional):
    kubectl get clusterroles,roles,clusterrolebindings,rolebindings -A -o json > cluster.json""")}


# ---- finding files -----------------------------------------------------------------
def _walk(top: Path):
    for here, folders, names in os.walk(top):
        folders[:] = sorted(f for f in folders if f not in SKIP and not (Path(here) / f / "report.sarif").exists())
        yield Path(here), sorted(names)


def look(folders: list[Path]) -> dict:
    """{option: value} for everything TrimGuard can use in these folders."""
    code, manifests, found = [], [], {"logs": [], "evidence": []}
    for top in folders:
        if top.is_file():
            _place(top, found, manifests)
            continue
        for here, names in _walk(top):
            if any(n.endswith(ENDINGS) for n in names):
                code.append(here)
            for n in names:
                _place(here / n, found, manifests)
    roots = _roots(code)
    if len(roots) > 1:
        lines = "\n".join(f"    trimguard --terraform {r}" + "".join(f" --logs {x}" for x in _short(found["logs"])) for r in roots[:12])
        raise ValueError(f"there are {len(roots)} separate Terraform projects here. Check one at a time:\n{lines}")
    if roots:
        found["terraform"] = roots[0]
    if manifests:
        found["k8s"] = Path(os.path.commonpath([m.parent for m in manifests]))
    return {k: v for k, v in found.items() if v}


def _short(paths: list[Path]) -> list[Path]:
    """The folders the logs are in."""
    return sorted({p.parent for p in paths})


def _roots(folders: list[Path]) -> list[Path]:
    """Terraform folders that no other folder here uses as a module."""
    used = set()
    for f in folders:
        for file in f.iterdir():
            if file.name.endswith(ENDINGS):
                for source in re.findall(r'"?source"?\s*[=:]\s*"(\.{1,2}/[^"]*)"', textfile.read(file)):
                    used.add((f / source).resolve())
    return [f for f in folders if f.resolve() not in used]


def _place(path: Path, found: dict, manifests: list):
    """Decide by its content what a file is. Files nobody knows are passed over."""
    name = path.name
    if name in ("trimguard.yaml", "trimguard.yml"):
        found["config"] = path
    elif name.endswith((".yaml", ".yml")):
        text = textfile.read(path)
        if "audit.k8s.io" in text and re.search(r"^kind:\s*Policy\b", text, re.M):
            found["audit_policy"] = path
        elif re.search(r"^\s*(- )?apiVersion:", text, re.M) and re.search(r"^\s*(- )?kind:", text, re.M) and _object(text):
            manifests.append(path)
    elif name.endswith(logs.NAMES) and not name.endswith((".tf.json", ".tofu.json")):
        kind = _json_kind(path)
        if kind == "logs":
            found["logs"].append(path)
        elif kind == "evidence":
            found["evidence"].append(path)
        elif kind:
            found[kind] = path


def _object(text: str) -> bool:
    """Not every YAML file with a kind is Kubernetes: a workflow or a chart template is not."""
    if "{{" in text:
        return False
    try:
        return any(isinstance(d, dict) and "kind" in d and "apiVersion" in d for d in yaml.safe_load_all(text))
    except yaml.YAMLError:
        return False


def _json_kind(path: Path) -> str:
    if logs.cloud_of(path):
        return "logs"
    if path.suffix != ".json" or path.stat().st_size > 200_000_000:
        return ""
    try:
        doc = textfile.load(path)
    except (ValueError, OSError):
        return ""
    if isinstance(doc, dict):
        if "EventSelectors" in doc or "AdvancedEventSelectors" in doc:
            return "trail"
        if "format_version" in doc and "values" in doc:
            return "state"
    try:
        return "evidence" if gcp.knows(doc) or azure.knows(doc) or live.knows(doc) or others.knows(doc) else ""
    except (AttributeError, TypeError):
        return ""


def told(found: dict) -> str:
    """One line per kind of file, so that a wrong guess is seen at once."""
    names = {"terraform": "Terraform code", "k8s": "Kubernetes YAML", "logs": "access logs", "trail": "trail settings",
             "state": "Terraform state", "audit_policy": "audit policy", "evidence": "extra evidence", "config": "settings"}
    line = []
    for key, name in names.items():
        value = found.get(key)
        if value:
            shown = value if not isinstance(value, list) else value[0] if len(value) == 1 else \
                f"{len(value)} files in {', '.join(map(str, _short(value)[:3]))}"
            line.append(f"  {name + ':':<18}{shown}")
    return "Found\n" + "\n".join(line)


# ---- the example and setup ------------------------------------------------------------
def demo(where: Path) -> Path:
    """A copy of the built-in example, so that every command can be tried on it."""
    if where.exists() and not (where / ".trimguard-demo").exists():
        raise ValueError(f"{where} exists already and is not the example. Run this in another folder")
    if where.exists():
        shutil.rmtree(where)
    shutil.copytree(Path(__file__).parent / "demo", where)
    (where / ".trimguard-demo").write_text("Made by trimguard --demo. It is replaced each time.\n")
    return where


def tools() -> Path:
    if os.environ.get("TRIMGUARD_TOOLS"):
        return Path(os.environ["TRIMGUARD_TOOLS"])
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_DATA_HOME")
    return Path(base or Path.home() / ".local" / "share") / "trimguard"


def opa_path() -> Path:
    return tools() / ("opa.exe" if os.name == "nt" else "opa")


def setup(say) -> Path:
    """Fetch Open Policy Agent and check it against the checksum written in this file."""
    cpu = {"amd64": "x86_64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())
    system = platform.system()
    if (system, cpu) not in OPA_FILES:
        raise RuntimeError(f"there is no ready-made Open Policy Agent for {system} on {cpu}. See "
                           "https://www.openpolicyagent.org/docs/latest/#running-opa")
    name, digest = OPA_FILES[system, cpu]
    say(f"Fetching {OPA}{name}")
    with urllib.request.urlopen(OPA + name, timeout=300) as answer:
        body = answer.read()
    if hashlib.sha256(body).hexdigest() != digest:
        raise RuntimeError("the downloaded file is not the one that was published, so it was thrown away")
    path = opa_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_suffix(".new")
    fresh.write_bytes(body)
    fresh.chmod(0o755)
    fresh.replace(path)
    say(f"Ready: {path}")
    return path


def logs_help(clouds=tuple(LOGS)) -> str:
    return "\n\n".join(f"{LOGS[c][0]}\n{LOGS[c][1]}" for c in clouds) + \
        "\n\nPut the files in one folder beside your code. The names do not matter, the content decides."



# ---- what to do next -------------------------------------------------------------------
def command(argv: list[str], *more, without=("--only", "--skip", "--advice", "--advice-model", "--open-pr", "--base"),
            flags=("--apply", "--open", "--demo", "--verified-only", "--fail-on-findings")) -> str:
    """The command that was run, with other endings."""
    kept, drop = [], False
    for a in argv:
        if drop:
            drop = False
        elif a in without:
            drop = True
        elif a not in flags and not a.startswith(tuple(w + "=" for w in without)):
            kept.append(a)
    return " ".join(["trimguard", *map(_quote, kept), *more])


def stale(until: str, today: date | None = None) -> int:
    """Days since the logs ended, when that is long. It is said on the screen only, so a report stays the same every day."""
    try:
        days = ((today or date.today()) - date.fromisoformat(until[:10])).days
    except ValueError:
        return 0
    return days if days > STALE_DAYS else 0


def undo_command(out: Path) -> str:
    return f"trimguard --undo {_quote(str(out))}"


def _quote(x: str) -> str:
    if os.name == "nt":
        return f'"{x}"' if " " in x else x
    return shlex.quote(x)


def numbers(text: str) -> set[str]:
    """"1,4-6,web" as {"1", "4", "5", "6", "web"}."""
    out = set()
    for part in filter(None, map(str.strip, text.split(","))):
        span = re.fullmatch(r"(\d+)-(\d+)", part)
        if span and int(span[1]) <= int(span[2]) <= 100_000:
            out |= {str(n) for n in range(int(span[1]), int(span[2]) + 1)}
        else:
            out.add(part.removeprefix("#"))
    return out


def summary(data: dict, argv: list[str], out: Path, applied=False) -> str:
    """The end of a run on the screen: what was found, and the next command to type."""
    live = [c for c in data["changes"] if not c["blocked"]]
    sure = [c for c in live if c["tier"] == "verified"]
    risky = [f for f in data["findings"] if not f["fixed"]]
    lines = [""]
    if live:
        ask = len(live) - len(sure)
        lines.append(f"{_count(len(live), 'change')} ready: {len(sure)} passed every check, {ask} need{'s' * (ask == 1)} your judgement")
        n = waits.groups([c["wait"] for c in live])
        if n["give"]:
            files = sorted({x for c in live if c["wait"] and not c["wait"]["ask"] for x in c["wait"]["give"]})
            lines.append(f"  {n['give']} of them may settle with a file: {'; '.join(files[:4])}{' and others' if len(files) > 4 else ''}")
        if n["until"]:
            days = sorted(c["wait"]["until"] for c in live if c["wait"] and not c["wait"]["ask"] and not c["wait"]["give"])
            self_ = "itself" if n["until"] == 1 else "themselves"
            lines.append(f"  {n['until']} of them may settle by {self_} with newer logs, the first on {days[0]}. Run it again then")
        for c in live[:15]:
            mark = "passed" if c["tier"] == "verified" else "judge" if c["wait"]["ask"] else "file" if c["wait"]["give"] else "wait"
            lines.append(f"  {c['number']:>3}  {mark:<7} {_short(c['title']):<59}{told_size(c)}")
        if len(live) > 15:
            lines.append(f"       and {len(live) - 15} more in the report")
    else:
        lines.append("No permission change is ready." + ("" if data["stats"]["clouds"] else " Without access logs none can be judged."))
    if stopped := sum(bool(c["blocked"]) and c["chosen"] for c in data["changes"]):
        lines.append(f"{stopped} more held back because a check failed. The report says why")
    if risky:
        worst = sum(f["severity"] in ("critical", "high") for f in risky)
        lines.append(f"{_count(len(risky), 'risky setting')} found, {worst} of them serious")
    steps = [f"Read the report: {out / 'report.html'}   (add --open to open it)"]
    if applied and live:
        steps += ["Look at the edits (git diff), then run `terraform plan` or `kubectl diff` and apply them as you always do",
                  f"To take the edits back:\n       {undo_command(out)}"]
        return "\n".join([*lines, "", "Your files are updated. Next", *(f"  {i}. {s}" for i, s in enumerate(steps, 1))])
    if sure:
        steps.append(f"Write the {len(sure)} that passed every check into your files:\n"
                     f"       {command(argv, '--verified-only', '--apply')}")
    if live:
        pick = ",".join(str(c["number"]) for c in live[:2])
        steps.append(f"Or choose by number:\n       {command(argv, '--only', pick, '--apply')}")
        steps.append(f"To take an --apply back:\n       {undo_command(out)}")
    idle = [d for d in data["idle"] if not d["off"]]
    if idle:
        lines.append(f"{_count(len(idle), 'identity')} in the code never used in the logs")
    if any(not d["hold"] for d in idle) and not any(c["kind"] == "quarantine" for c in data["changes"]):
        steps.append(f"Switch off identities nobody uses, without deleting them:\n       {command(argv, '--quarantine')}")
    if any(f.get("repair") for f in risky):
        ids = next(f["id"] for f in risky if f.get("repair"))
        steps.append(f"Repair a risky setting too:\n       {command(argv, '--fix', ids)}")
    return "\n".join([*lines, "", "Next", *(f"  {i}. {s}" for i, s in enumerate(steps, 1))])


def _count(n: int, word: str) -> str:
    verb = {"change": " is" if n == 1 else " are"}.get(word, "")
    many = word[:-1] + "ies" if word.endswith("ty") else word + "s"
    return f"{n} {word if n == 1 else many}{verb}"


def _short(title: str, width=58) -> str:
    return title if len(title) <= width else title[:width - 3] + "..."


def told_size(c: dict) -> str:
    gone = c["verdicts"].get("unused", 0) + c["verdicts"].get("assumed", 0)
    return f"removes {gone:,} of {c['decision_count']:,} permissions" if gone else ""


# ---- applying and taking back ------------------------------------------------------------
def apply(files: dict[str, str], out: Path):
    """Write the changes, and remember what the files were."""
    folder = out / "applied"
    folder.mkdir(parents=True, exist_ok=True)
    old = {f: Path(f).read_bytes() for f in files}
    number = max((int(p.stem) for p in folder.glob("*.json") if p.stem.isdigit()), default=0) + 1
    record = {f: {"before": base64.b64encode(b).decode()} for f, b in old.items()}
    path = folder / f"{number}.json"
    path.write_text(json.dumps(record, indent=1), encoding="utf-8")  # first, in case writing stops half way
    for f, text in files.items():
        textfile.write(f, text)
        record[f]["after"] = _digest(Path(f).read_bytes())
    path.write_text(json.dumps(record, indent=1), encoding="utf-8")


def _digest(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def undo(out: Path) -> list[str]:
    """Put back the files as they were before the last --apply. Files edited since then stop it."""
    records = sorted((p for p in (out / "applied").glob("*.json") if p.stem.isdigit()), key=lambda p: int(p.stem))
    if not records:
        raise ValueError(f"{out} holds no --apply to take back")
    record = json.loads(records[-1].read_text(encoding="utf-8"))
    before = {f: base64.b64decode(r["before"]) for f, r in record.items()}
    edited = [f for f, r in record.items() if not Path(f).exists() or
              Path(f).read_bytes() != before[f] and _digest(Path(f).read_bytes()) != r.get("after", "")]
    if edited:
        raise ValueError(f"{', '.join(edited)} was edited after the --apply, so nothing was put back. Use git to take "
                         "back only these changes")
    for f, raw in before.items():
        Path(f).write_bytes(raw)
    records[-1].replace(records[-1].with_suffix(".undone"))
    return sorted(before)
