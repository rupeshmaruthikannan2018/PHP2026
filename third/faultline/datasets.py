"""Named collections of tasks that keep every earlier version, with a part set aside for honest tests.

Whoever tunes an agent on tasks and then measures it on the same tasks fools
themselves. So three in ten tasks belong to the test part. Which ones follows
from the task itself, so a task never changes sides, in any version. The test
part can be compared on, but not learned from, and every use is counted.
"""
from __future__ import annotations

from typing import Any

from .trace import mark

DEVELOP, TEST = "develop", "test"


def part(task: Any) -> str:
    return TEST if int(mark(task), 16) % 10 < 3 else DEVELOP


class LockedTask(ValueError):
    """Something was about to learn from a task that is set aside for tests."""


def add(store, name: str, tasks: list, replace: bool = False) -> dict:
    """A new version with these tasks added, or with only these. Nothing happens if that changes nothing."""
    if not name or any(c in name for c in ":@ /\\"):
        raise ValueError("a dataset needs a name without spaces, colons or slashes")
    before = store.dataset(name) or {"version": 0, "tasks": []}
    known = {mark(t): t for t in before["tasks"]}
    given = {mark(t): t for t in tasks}
    now = given if replace else {**known, **given}
    added, removed = [k for k in now if k not in known], [k for k in known if k not in now]
    if added or removed:
        store.save_dataset(name, before["version"] + 1, list(now.values()))
    return {"version": before["version"] + bool(added or removed), "tasks": len(now), "added": len(added), "removed": len(removed),
            "test": sum(part(t) == TEST for t in now.values())}


def read(store, spec: str, for_test: bool = False) -> tuple[list, str]:
    """Tasks for ``NAME``, ``NAME@2`` or ``NAME:test``, and in words which ones they are."""
    name, _, wanted = spec.partition(":")
    name, _, version = name.partition("@")
    wanted = wanted or DEVELOP
    if wanted not in (DEVELOP, TEST) or version and not version.isdigit():
        raise ValueError(f"write a dataset as NAME, NAME@2 or NAME:test, not {spec!r}")
    if wanted == TEST and not for_test:
        raise LockedTask("the test part of a dataset is set aside. Only `faultline compare` and `faultline rulebook try` may use it")
    found = store.dataset(name, int(version) if version else None)
    if found is None:
        raise ValueError(f"there is no dataset {name!r}" + (f" with version {version}" if version else ""))
    tasks = [t for t in found["tasks"] if part(t) == wanted]
    if wanted == TEST:
        store.count_use(name)
    return tasks, f"{name}, version {found['version']}, {wanted} part"


def locked(store) -> set[str]:
    """Every task that is set aside for tests in any version of any dataset."""
    return {mark(t) for name in {d["name"] for d in store.datasets()} for v in store.dataset_versions(name) for t in v["tasks"] if part(t) == TEST}
