"""Model clients. Anything callable as model(messages, tools, seed) works."""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request


class ModelError(RuntimeError):
    """The model could not be reached or answered with an error.

    Kept apart from agent failures: an outage says nothing about the agent.
    """


class LimitReached(ModelError):
    """The model calls or the money allowed for this work are used up."""


def about_model(model) -> dict:
    """What a run should remember about the model that decided it, also through rules or a changed prompt around it."""
    out: dict = {}
    while model is not None:
        if callable(getattr(model, "about", None)):
            out = {**model.about(), **out}
        elif not hasattr(model, "model"):
            out.setdefault("model", str(getattr(model, "name", "") or getattr(model, "__qualname__", type(model).__name__)))
        model = getattr(model, "model", None) if not isinstance(model, OpenAIModel) else None
    return out


class Meter:
    """Counts what a piece of work asks of models, and stops it at a limit.

    The number of calls is never exceeded. Money is only known once a reply is
    there, so calls already on their way when it runs out are still paid for.
    """

    def __init__(self, max_calls: int | None = None, max_cost: float | None = None, price: tuple | None = None):
        if max_cost is not None and price is None:
            raise ValueError("a limit on money needs the price of the model")
        self.max_calls, self.max_cost, self.price = max_calls, max_cost, price
        self.calls = self.tokens = self.tokens_in = 0
        self._lock = threading.Lock()

    @property
    def cost(self) -> float | None:
        return (self.tokens_in * self.price[0] + self.tokens * self.price[1]) / 1e6 if self.price else None

    def take(self) -> None:
        with self._lock:
            if self.max_calls is not None and self.calls >= self.max_calls:
                raise LimitReached(f"the limit of {self.max_calls} model calls is reached")
            if self.max_cost is not None and self.cost >= self.max_cost:
                raise LimitReached(f"the limit of {self.price[2] if len(self.price) > 2 else ''}{self.max_cost:g} is reached")
            self.calls += 1

    def used(self, reply: dict) -> None:
        with self._lock:
            self.tokens += reply.get("_tokens", 0)
            self.tokens_in += reply.get("_tokens_in", 0)

    def wrap(self, model) -> "Metered":
        return Metered(model, self)


class Metered:
    def __init__(self, model, meter: Meter):
        self.model, self.meter, self.name = model, meter, getattr(model, "name", "")

    def __call__(self, *args, **kwargs) -> dict:
        self.meter.take()
        reply = self.model(*args, **kwargs)
        self.meter.used(reply)
        return reply


def any_model(model) -> bool:
    """Whether a client, or the one inside rules around it, was told to use whichever model the agent names."""
    while model is not None and not isinstance(model, OpenAIModel):
        model = getattr(model, "model", None)
    return model is not None and model.model == "*"


class OpenAIModel:
    """Any OpenAI-compatible chat endpoint (llama.cpp, vLLM, Ollama, NVIDIA, OpenAI...).

    The name ``*`` stands for whichever model the agent itself asks for.
    """

    def __init__(self, base_url: str, model: str, key_env: str | None = None,
                 temperature: float = 0.7, max_tokens: int = 512, timeout: float = 120,
                 retries: int = 6, extra: dict | None = None):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.key_env = key_env
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.retries = retries
        self.extra = extra or {}

    @property
    def name(self) -> str:
        return self.model

    def about(self) -> dict:
        address = self.base_url.split("://")[-1].split("@")[-1].split("?")[0]
        return {"model": self.model, "service": address, "temperature": self.temperature, "max_tokens": self.max_tokens, **({"extra": self.extra} if self.extra else {})}

    def __call__(self, messages, tools=None, seed=None, **params) -> dict:
        body = {"model": self.model, "messages": messages, "temperature": self.temperature,
                "max_tokens": self.max_tokens, **self.extra, **params}
        if tools:
            body["tools"] = tools
        if seed is not None:
            body["seed"] = seed
        headers = {"Content-Type": "application/json"}
        if self.key_env:
            key = os.environ.get(self.key_env)
            if not key:
                raise ModelError(f"set the {self.key_env} environment variable")
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(self.base_url + "/chat/completions",
                                         json.dumps(body).encode(), headers)
        for attempt in range(self.retries + 1):
            wait = 0.0
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as reply:
                    data = json.load(reply)
                message = data["choices"][0]["message"]
                clean = {"role": "assistant", "content": message.get("content") or ""}
                if message.get("tool_calls"):
                    clean["tool_calls"] = [
                        {"id": f"call_{i}", "type": "function",
                         "function": {"name": c["function"]["name"],
                                      "arguments": c["function"].get("arguments") or "{}"}}
                        for i, c in enumerate(message["tool_calls"])
                    ]
                clean["_by"] = " ".join(str(data[k]) for k in ("model", "system_fingerprint") if data.get(k))
                usage = data.get("usage") or {}
                clean["_tokens"], clean["_tokens_in"] = usage.get("completion_tokens") or 0, usage.get("prompt_tokens") or 0
                return clean
            except urllib.error.HTTPError as err:
                detail = err.read()[:300].decode(errors="replace")
                if err.code not in (408, 409, 429) and err.code < 500 or attempt == self.retries:
                    raise ModelError(f"HTTP {err.code}: {detail}") from err
                try:  # a service that limits the rate usually says how long to wait
                    wait = min(max(float(err.headers.get("Retry-After") or 0), 0.0), 120.0)
                except ValueError:
                    pass
            except (OSError, ValueError, KeyError, IndexError) as err:
                if attempt == self.retries:
                    raise ModelError(str(err)) from err
            time.sleep(wait or min(2 ** attempt, 20))
        raise ModelError("unreachable")
