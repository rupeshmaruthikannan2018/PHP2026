"""A small language model run in-process, answering many replays per batch.

SmolLM2-135M is weak, but it is a real language model that makes its own
mistakes, and it is fast enough on a laptop CPU to repeat a run hundreds of
times. Decisions are written as one JSON object per turn.
"""
import json
import queue
import re
import threading

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoTokenizer


def render_action(message: dict) -> str:
    calls = message.get("tool_calls")
    if not calls:
        return message.get("content") or ""
    call = calls[0]["function"]
    return json.dumps({"tool": call["name"], **json.loads(call["arguments"])})


def render(messages: list[dict]) -> str:
    """The rule book and tool list are left out: this model was taught them by examples."""
    parts = []
    for m in messages:
        if m["role"] == "system":
            continue
        role = "user" if m["role"] == "tool" else m["role"]
        text = render_action(m) if role == "assistant" else m["content"]
        parts.append(f"<|im_start|>{role}\n{text}<|im_end|>\n")
    return "".join(parts) + "<|im_start|>assistant\n"


def parse(text: str) -> dict:
    match = re.search(r"\{.*?\}", text, re.S)
    try:
        data = json.loads(match.group(0))
        name = data.pop("tool")
    except (AttributeError, ValueError, KeyError, TypeError):
        return {"role": "assistant", "content": text.strip()}
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": "call_0", "type": "function", "function": {"name": str(name), "arguments": json.dumps(data)}}]}


class SmallModel:
    def __init__(self, path: str, temperature: float = 0.7, max_tokens: int = 48, batch: int = 64, wait: float = 0.01):
        self.name = str(path).rstrip("/").split("/")[-1]
        self.temperature, self.max_tokens, self.batch, self.wait = temperature, max_tokens, batch, wait
        self.tokenizer = AutoTokenizer.from_pretrained(path)
        self.net = AutoModelForCausalLM.from_pretrained(path, dtype=torch.bfloat16).eval()
        self.end = self.tokenizer.convert_tokens_to_ids("<|im_end|>")
        self._queue: queue.Queue = queue.Queue()
        threading.Thread(target=self._loop, daemon=True).start()

    def __call__(self, messages, tools=None, seed=None, **_) -> dict:
        slot = {"ids": self.tokenizer(render(messages), add_special_tokens=False)["input_ids"],
                "rng": np.random.default_rng(seed), "done": threading.Event()}
        self._queue.put(slot)
        slot["done"].wait()
        if "error" in slot:
            raise slot["error"]
        return {**parse(slot["text"]), "_tokens": slot["n"]}

    def _loop(self):
        while True:
            slots = [self._queue.get()]
            try:
                while len(slots) < self.batch:
                    slots.append(self._queue.get(timeout=self.wait))
            except queue.Empty:
                pass
            try:
                self._answer(slots)
            except Exception as err:
                for slot in slots:
                    slot["error"] = err
            for slot in slots:
                slot["done"].set()

    @torch.inference_mode()
    def _answer(self, slots):
        # Replays of one step share a prompt, so each distinct prompt is read once.
        distinct = {tuple(s["ids"]): None for s in slots}
        rows = {ids: n for n, ids in enumerate(distinct)}
        which = torch.tensor([rows[tuple(s["ids"])] for s in slots])
        size, width = len(slots), max(map(len, rows))
        ids = torch.full((len(rows), width), self.end)
        mask = torch.zeros((len(rows), width), dtype=torch.long)
        for tokens, n in rows.items():
            ids[n, width - len(tokens):] = torch.tensor(tokens)
            mask[n, width - len(tokens):] = 1
        position = (mask.cumsum(1) - 1).clamp(min=0)
        out = self.net(ids, attention_mask=mask, position_ids=position, use_cache=True, logits_to_keep=1)
        cache = out.past_key_values
        cache.batch_select_indices(which)
        logits, last = out.logits[which, -1], position[which, -1:]
        mask = torch.cat([mask[which], torch.ones((size, self.max_tokens), dtype=torch.long)], 1)
        answers, open_ = [[] for _ in slots], [True] * size
        for n in range(self.max_tokens):
            values, tokens = logits.float().topk(20)
            chosen = []
            for i, slot in enumerate(slots):
                if self.temperature <= 0:
                    pick = 0
                else:
                    p = np.exp((values[i].double().numpy() - float(values[i, 0])) / self.temperature)
                    pick = int(np.searchsorted(np.cumsum(p / p.sum()), slot["rng"].random()))
                token = int(tokens[i, min(pick, 19)])
                if open_[i] and token != self.end:
                    answers[i].append(token)
                else:
                    open_[i], token = False, self.end
                chosen.append(token)
            if not any(open_):
                break
            last = last + 1
            out = self.net(torch.tensor(chosen)[:, None], attention_mask=mask[:, :width + n + 1],
                           position_ids=last, past_key_values=cache, use_cache=True)
            logits = out.logits[:, -1]
        for slot, answer in zip(slots, answers):
            slot["text"], slot["n"] = self.tokenizer.decode(answer), len(answer)
