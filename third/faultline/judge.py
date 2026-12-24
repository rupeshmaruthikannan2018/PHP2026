"""Ask a model to read a failed run and guess the step. A guess, not a proof.

Useful for imported runs that cannot be replayed, and as the baseline the
replay method is measured against.
"""
from __future__ import annotations

import re

from .trace import Run, describe

PROMPT = """An AI agent failed a task. Find the first step whose decision made the failure happen.

Instructions the agent had:
{system}

Task: {task}
Why it failed: {reason}

Steps:
{steps}

Answer with one line in this form and nothing else:
STEP <number>: <reason in one sentence>"""


def guess(run: Run, model, limit: int = 600) -> tuple[int | None, str]:
    first = run.steps[0].messages if run.steps else []
    system = "\n".join(m.get("content") or "" for m in first if m["role"] == "system")
    task = "\n".join(m.get("content") or "" for m in first if m["role"] == "user")
    lines = []
    for n, step in enumerate(run.steps, 1):
        lines.append(f"{n}. {describe(step.response)[:limit]}")
        lines += [f"   result: {r.result[:limit]}" for r in step.results]
    reply = model([{"role": "user", "content": PROMPT.format(
        system=system, task=task, reason=run.reason, steps="\n".join(lines))}], seed=0)
    text = (reply.get("content") or "").strip()
    match = re.search(r"STEP\D{0,3}(\d+)", text, re.I)
    if not match or not 1 <= int(match.group(1)) <= len(run.steps):
        return None, text
    return int(match.group(1)) - 1, text.split(":", 1)[-1].strip()
