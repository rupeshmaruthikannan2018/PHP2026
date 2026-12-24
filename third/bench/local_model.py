"""Qwen3 on a local llama.cpp server, using raw completions.

The server's own tool-call mode samples through a grammar, which is several
times slower on a CPU. Here the server only applies the chat template and
generates text; the <tool_call> blocks are parsed below.
"""
import json
import re
import time
import urllib.request

from faultline import ModelError

CALL = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


def parse_reply(text: str) -> dict:
    calls = []
    for block in CALL.findall(text):
        try:
            data = json.loads(block)
            calls.append({"id": f"call_{len(calls)}", "type": "function", "function": {
                "name": str(data["name"]), "arguments": json.dumps(data.get("arguments", {}))}})
        except (ValueError, KeyError, TypeError):
            continue
    message = {"role": "assistant", "content": CALL.sub("", text).replace("<think>", "").replace("</think>", "").strip()}
    if calls:
        message["tool_calls"] = calls
    return message


class LocalModel:
    def __init__(self, port: int, name: str, temperature: float = 0.7, max_tokens: int = 80):
        self.url, self.name = f"http://127.0.0.1:{port}", name
        self.temperature, self.max_tokens = temperature, max_tokens

    def _post(self, path: str, body: dict) -> dict:
        request = urllib.request.Request(self.url + path, json.dumps(body).encode(),
                                         {"Content-Type": "application/json"})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(request, timeout=300) as reply:
                    return json.load(reply)
            except (OSError, ValueError) as err:
                if attempt == 3:
                    raise ModelError(str(err)) from err
                time.sleep(1 + attempt)

    def prompt(self, messages, tools) -> str:
        body = {"messages": messages, "chat_template_kwargs": {"enable_thinking": False}}
        if tools:
            body["tools"] = tools
        return self._post("/apply-template", body)["prompt"]

    def __call__(self, messages, tools=None, seed=None, **_) -> dict:
        data = self._post("/completion", {
            "prompt": self.prompt(messages, tools), "n_predict": self.max_tokens, "cache_prompt": True,
            "temperature": self.temperature, "top_k": 20, "top_p": 0.95, "min_p": 0,
            "samplers": ["top_k", "top_p", "temperature"], "seed": 0 if seed is None else seed % 2**31})
        message = parse_reply(data["content"])
        message["_tokens"] = data["tokens_predicted"]
        return message
