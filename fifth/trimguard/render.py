"""Helm charts and Kustomize folders, written out by their own programs. What comes out is judged, and changed by hand."""
from __future__ import annotations

import subprocess
from pathlib import Path

KUSTOMIZE = ("kustomization.yaml", "kustomization.yml", "Kustomization")


def _run(command: list[str], what: str) -> str:
    try:
        run = subprocess.run(command, capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        raise RuntimeError(f"{what} needs the {command[0]} command") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{what}: {command[0]} gave no answer in two minutes") from None
    if run.returncode:
        raise ValueError(f"{what}: {run.stderr.strip()[-400:]}")
    return run.stdout


def _tops(folders: list[Path]) -> list[Path]:
    return [f for f in folders if not any(o != f and f.is_relative_to(o) for o in folders)]


def _used(folder: Path) -> set[Path]:
    """The folders a kustomization takes in."""
    import yaml
    file = next(folder / n for n in KUSTOMIZE if (folder / n).exists())
    doc = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    names = [x for k in ("resources", "bases", "components") for x in doc.get(k) or []]
    return {(folder / n).resolve() for n in names if "://" not in str(n) and (folder / n).is_dir()}


def render(root: Path, to: Path, values=(), namespace: str = "") -> tuple[dict, list[Path]]:
    """({written file: the file it is made from}, folders whose own files are not to be read as they are)."""
    root, made = Path(root).resolve(), {}
    charts = _tops([p.parent for p in sorted(root.rglob("Chart.yaml"))])
    folders = sorted({p.parent for n in KUSTOMIZE for p in root.rglob(n) if not any(p.is_relative_to(c) for c in charts)})
    used = set().union(*map(_used, folders))
    for i, chart in enumerate(charts):
        command = ["helm", "template", chart.name, str(chart), *(x for v in values for x in ("--values", str(v))),
                   *(["--namespace", namespace] if namespace else [])]
        (to / f"helm{i}.yaml").write_text(_run(command, f"The Helm chart {chart.name}"), encoding="utf-8")
        made[to / f"helm{i}.yaml"] = chart / "Chart.yaml"
    for i, folder in enumerate(f for f in folders if f.resolve() not in used):
        text = _run(["kubectl", "kustomize", str(folder)], f"The Kustomize folder {folder.name}")
        (to / f"kustomize{i}.yaml").write_text(text, encoding="utf-8")
        made[to / f"kustomize{i}.yaml"] = next(folder / n for n in KUSTOMIZE if (folder / n).exists())
    taken = [*charts, *folders]
    return made, taken
