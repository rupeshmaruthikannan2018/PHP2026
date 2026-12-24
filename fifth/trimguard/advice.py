"""Optional advice from a language model: which removed permission may still belong to the same job?

Logs cannot show a job that runs once a year. Often the rest of the job gives it away: whoever creates
network interfaces will delete them one day. Seeing that takes judgement, so a model may help.

A model that writes sentences gets facts wrong in ways no check catches (see docs/reading-notes.md), so
this one writes none. It gets a numbered list and answers with numbers. A number that is not on
the list voids the answer, and only what it picks again after the list was shuffled counts. Every word
the reader sees is written here, from checked facts. No name of yours is sent, only names of permissions.

That stops invented facts, not poor judgement. So before each use the model sits an exam (exam.py): jobs whose
needs are known. When fewer than three in four of its picks are right, its suggestions are not shown.

It runs after everything is decided. A fixed rule (kin.py) has found the plain cases already, so
it is asked about the rest only. The answer goes to advice.json and a marked box in the report,
and nothing reads it back. It is off unless an address is given. Any server with the OpenAI chat format
works: a model on your own computer (Ollama, llama.cpp, vLLM) or a hosted one.
"""
from __future__ import annotations

import json
import random
import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from . import exam
from .iam import rank

LIMIT = 30  # changes to ask about; those that need a person's judgement come first
USED, PICKS = 25, 8  # how many used permissions the model sees, and how many removed ones it may pick
PASSES = 2
_NAME = re.compile(r"[A-Za-z][\w./:-]*( [a-z][a-z/]*(\.(apps|batch|autoscaling|policy|[a-z.]*k8s\.io))?)?")
ASK = """A program watched which cloud permissions a job used, and removes the ones it never used.
Some jobs have rare steps the watching missed, such as deleting what they create, or stopping what they start.
You get the permissions the job USED and a numbered list of REMOVED ones.
Pick the numbers of removed permissions that the same job would very likely need for a rare step.
Pick only clear cases. An empty list is a good answer.
Answer with JSON only, for example {"needed": [3, 7]} or {"needed": []}."""


def _public(permission: str) -> bool:
    """A name every customer of the cloud shares. A Kubernetes type from a group of your own is not."""
    return bool(_NAME.fullmatch(permission))


def read(raw: str, listed: int) -> list | None:
    """The numbers in an answer, or None when it is anything but a short list of numbers from the list."""
    found = re.search(r"\{[^{}]*\}", raw or "")
    try:
        needed = json.loads(found[0])["needed"] if found else None
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(needed, list) or len(needed) > PICKS or \
            any(type(n) is not int or not 1 <= n <= listed for n in needed):
        return None
    return sorted(set(needed))


def _post(url: str, key: str, body: dict, wait: float) -> dict:
    head = {"Content-Type": "application/json", "User-Agent": "trimguard"}
    if key:
        head["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, json.dumps(body).encode(), head)
    with urllib.request.urlopen(req, timeout=wait) as r:
        return json.loads(r.read(2_000_000))


def pick(used: list, listed: list, url: str, model: str, key: str = "", wait: float = 120) -> list | None:
    """Permissions picked every time, whatever the order of the list. None when an answer did not follow the rules."""
    agreed = None
    for turn in range(PASSES):
        order = sorted(listed)
        random.Random(f"{turn} {order}").shuffle(order)
        text = "USED:\n" + "\n".join(sorted(used)[:USED]) + "\n\nREMOVED:\n" + \
            "\n".join(f"{i}. {p}" for i, p in enumerate(order, 1))
        shape = {"type": "object", "properties": {"needed": {"type": "array", "items": {"type": "integer"}, "maxItems": PICKS}},
                 "required": ["needed"], "additionalProperties": False}
        body = {"model": model, "temperature": 0, "max_tokens": 2000, "messages": [
            {"role": "system", "content": ASK}, {"role": "user", "content": text}]}
        try:
            reply = _post(url, key, {**body, "response_format": {
                "type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": shape}}}, wait)
        except urllib.error.HTTPError as err:
            if err.code not in (400, 422):
                raise
            reply = _post(url, key, body, wait)  # a server that cannot force the form; the answer is checked either way
        numbers = read(reply["choices"][0]["message"]["content"], len(order))
        if numbers is None:
            return None
        chosen = {order[n - 1] for n in numbers}
        agreed = chosen if agreed is None else agreed & chosen
        if not agreed:
            break
    return sorted(agreed, key=rank)


def ask(report: dict, url: str, model: str, key: str = "", workers: int = 4, wait: float = 120) -> dict:
    """{"model", "exam", "items": {change title: {"picks", "asked"}}, "dropped", "failed"}. Never raises for a bad answer."""
    if urlsplit(url).scheme not in ("http", "https"):
        raise ValueError(f"{url} is not a web address")
    if key and urlsplit(url).scheme == "http" and urlsplit(url).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("the key would travel unprotected; use https")
    url = url.rstrip("/")
    url = url if url.endswith("/chat/completions") else url + "/chat/completions"
    todo = []
    for c in report["changes"]:
        used = [d["action"] for d in c["decisions"] if d["verdict"] == "used" and _public(d["action"])]
        listed = [p for p in c["near"] if _public(p)]
        if used and listed and not c["blocked"]:
            todo.append((c["tier"] != "review", c["title"], used, listed))
    todo = sorted(todo, key=lambda x: x[0])[:LIMIT]

    def one(item):
        _, title, used, listed = item
        try:
            return title, pick(used, listed, url, model, key, wait), len(listed), ""
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as err:
            return title, None, 0, f"{type(err).__name__}: {err}"
    result, answers = None, []
    with ThreadPoolExecutor(workers) as pool:
        if todo:
            try:
                result = exam.sit(lambda used, listed: pick(used, listed, url, model, key, wait), pool)
            except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as err:
                answers = [("", None, 0, f"{type(err).__name__}: {err}")]
        if result and result["passed"]:
            answers = list(pool.map(one, todo))
    return {"model": model, "exam": result, "items": {t: {"picks": p, "asked": n} for t, p, n, _ in answers if p is not None},
            "dropped": sum(p is None and not e for _, p, _, e in answers), "failed": sum(bool(e) for *_, e in answers),
            "first_error": next((e for *_, e in answers if e), "")}
