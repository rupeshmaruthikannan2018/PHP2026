"""Model clients. Anything callable as model(messages, tools, seed) works."""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request


class ModelError(RuntimeError):
    """The model could not be reached or answered with an error.

    Kept apart from agent failures: an outage says nothing about the agent.
    """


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
