"""Turn a proven failure into a regression test and a training example."""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from .diagnose import Proof
from .replay import Harness, replay
from .stats import wilson
from .trace import Run, action_key


def make_lesson(run: Run, proof: Proof) -> dict:
    """Refuses anything the replays did not confirm: a wrong lesson is worse than none."""
    if not proof.confirmed:
        raise ValueError("only a confirmed fix can become a test or a training example")
    return {
        "run_id": run.id, "agent": run.agent, "step": proof.step, "reason": run.reason,
        "prefix": replace(run, steps=run.steps[:proof.step + 1]).to_dict(),
        "good": proof.fix, "bad": run.steps[proof.step].response,
        "repaired": proof.repaired,
        "evidence": {"fixed": [proof.fixed_passes, proof.fixed_runs],
                     "kept": [proof.kept_passes, proof.kept_runs],
                     "p_value": proof.p_value, "found_by": proof.found_by},
    }


def run_lesson(lesson: dict, harness: Harness, model, samples: int = 10, workers: int = 8, seed: int = 90) -> dict:
    """Put the agent back in front of the decision it got wrong and count how it does."""
    run = Run.from_dict(lesson["prefix"])
    step, bad = lesson["step"], action_key(lesson["bad"])
    with ThreadPoolExecutor(workers) as pool:
        branches = list(pool.map(
            lambda i: replay(harness, run, model, step, seed=seed * 100_000 + i), range(samples)))
    passes = sum(b.passed for b in branches)
    repeated = sum(len(b.steps) > step and action_key(b.steps[step].response) == bad for b in branches)
    low, high = wilson(passes, samples)
    return {"run_id": lesson["run_id"], "step": step, "passes": passes, "samples": samples,
            "low": low, "high": high, "repeated_mistake": repeated}


FORMATS = ("repaired", "dpo", "sft", "openai-dpo")


def training_rows(lessons: list[dict], fmt: str = "repaired") -> list[dict]:
    """``repaired``: the whole run as it went once the decision was fixed.
    ``dpo``: prompt/chosen/rejected messages, as TRL reads them.
    ``sft``: the conversation ending in the good decision.
    ``openai-dpo``: OpenAI's preference fine-tuning layout.
    """
    rows = []
    for lesson in lessons:
        at = lesson["prefix"]["steps"][lesson["step"]]
        if fmt == "repaired":
            rows.append({"messages": lesson["repaired"], "tools": at["tools"]})
        elif fmt == "dpo":
            rows.append({"prompt": at["messages"], "chosen": [lesson["good"]], "rejected": [lesson["bad"]],
                         "tools": at["tools"]})
        elif fmt == "sft":
            rows.append({"messages": at["messages"] + [lesson["good"]], "tools": at["tools"]})
        elif fmt == "openai-dpo":
            rows.append({"input": {"messages": at["messages"], "tools": at["tools"]},
                         "preferred_output": [lesson["good"]], "non_preferred_output": [lesson["bad"]]})
        else:
            raise ValueError(f"unknown format {fmt!r}, use one of {', '.join(FORMATS)}")
    return rows


def to_jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)


def write_tests(lessons: list[dict], folder: str | Path) -> list[Path]:
    """One JSON file per lesson, run with ``faultline test``."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    paths = []
    for lesson in lessons:
        path = folder / f"{lesson['run_id']}-step{lesson['step'] + 1}.json"
        path.write_text(json.dumps(lesson, indent=1, ensure_ascii=False), encoding="utf-8", errors="replace")
        paths.append(path)
    return paths
