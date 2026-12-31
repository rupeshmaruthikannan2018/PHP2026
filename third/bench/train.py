"""Fine-tune the small model: from worked examples (sft) or from chosen/rejected pairs (dpo)."""
import argparse
import json
import random
import time

import torch
import torch.nn.functional as F
from transformers import AutoModelForCausalLM, AutoTokenizer

from bench.small_model import render, render_action


def encode(tokenizer, messages, answer=None):
    """Token ids and which of them to learn: ``answer``, or every decision when there is none."""
    ids, learn = [], []

    def put(text, wanted):
        new = tokenizer(text, add_special_tokens=False)["input_ids"]
        ids.extend(new)
        learn.extend([int(wanted)] * len(new))

    if answer is not None:
        put(render(messages), False)
        put(render_action(answer) + "<|im_end|>\n", True)
        return ids, learn
    done = 0
    for i, message in enumerate(messages):
        if message["role"] == "assistant":
            put(render(messages[:i])[done:], False)
            put(render_action(message) + "<|im_end|>\n", True)
            done = len(render(messages[:i + 1])) - len("<|im_start|>assistant\n")
    return ids, learn


def log_probs(net, rows, pad):
    """Summed log probability of the learned tokens in each row, and how many there are."""
    width = max(len(ids) for ids, _ in rows)
    ids = torch.full((len(rows), width), pad)
    attend = torch.zeros((len(rows), width), dtype=torch.long)
    learn = torch.zeros((len(rows), width))
    for i, (tokens, wanted) in enumerate(rows):
        ids[i, :len(tokens)] = torch.tensor(tokens)
        attend[i, :len(tokens)] = 1
        learn[i, :len(tokens)] = torch.tensor(wanted, dtype=torch.float)
    hidden = net.model(ids, attention_mask=attend).last_hidden_state[:, :-1]
    row, col = learn[:, 1:].nonzero(as_tuple=True)  # the output layer is only needed there
    logits = net.lm_head(hidden[row, col]).float()
    picked = -F.cross_entropy(logits, ids[:, 1:][row, col], reduction="none")
    return torch.zeros(len(rows)).index_add(0, row, picked), learn[:, 1:].sum(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["sft", "dpo"])
    ap.add_argument("base")
    ap.add_argument("data", help="JSON Lines from `faultline export`")
    ap.add_argument("out")
    ap.add_argument("--epochs", type=int, default=1)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--micro", type=int, default=4)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--beta", type=float, default=0.1)
    ap.add_argument("--keep", help="sft rows mixed into dpo batches so old skills are not lost")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)
    tokenizer = AutoTokenizer.from_pretrained(args.base)
    net = AutoModelForCausalLM.from_pretrained(args.base, dtype=torch.float32)
    pad = tokenizer.convert_tokens_to_ids("<|im_end|>")

    def sft_rows(path):
        rows = [json.loads(line) for line in open(path)]
        return [encode(tokenizer, r["messages"]) if r.get("learn") else
                encode(tokenizer, r["messages"][:-1], r["messages"][-1]) for r in rows]

    if args.mode == "sft":
        data, keep = sft_rows(args.data), []
    else:
        rows = [json.loads(line) for line in open(args.data)]
        data = [(encode(tokenizer, r["prompt"], r["chosen"][0]), encode(tokenizer, r["prompt"], r["rejected"][0]))
                for r in rows]
        keep = sft_rows(args.keep) if args.keep else []
        with torch.inference_mode(), torch.autocast("cpu", torch.bfloat16):
            before = [log_probs(net, list(pair), pad)[0] for pair in data]
        data = [(good, bad, old.clone()) for (good, bad), old in zip(data, before)]

    steps = args.epochs * (len(data) // args.batch or 1)
    optimiser = torch.optim.AdamW(net.parameters(), lr=args.lr, weight_decay=0.01)
    schedule = torch.optim.lr_scheduler.OneCycleLR(optimiser, args.lr, total_steps=steps + 1, pct_start=0.1)
    started, n = time.time(), 0
    net.train()
    for _ in range(args.epochs):
        rng.shuffle(data)
        for i in range(0, max(1, len(data) - args.batch + 1), args.batch):
            chunk, total = data[i:i + args.batch], 0.0
            for j in range(0, len(chunk), args.micro):  # small pieces keep memory low
                piece = chunk[j:j + args.micro]
                with torch.autocast("cpu", torch.bfloat16):
                    if args.mode == "sft":
                        lp, count = log_probs(net, piece, pad)
                        loss = -lp.sum() / count.sum()
                    else:
                        lp, count = log_probs(net, [c[0] for c in piece] + [c[1] for c in piece], pad)
                        half, old = len(piece), torch.stack([c[2] for c in piece])
                        margin = (lp[:half] - lp[half:]) - (old[:, 0] - old[:, 1])
                        loss = -F.logsigmoid(args.beta * margin).mean() - lp[:half].sum() / count[:half].sum()
                        if keep:
                            lp, count = log_probs(net, rng.sample(keep, min(args.micro, len(keep))), pad)
                            loss = loss - lp.sum() / count.sum()
                loss = loss * len(piece) / len(chunk)
                loss.backward()
                total += loss.item()
            torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            optimiser.step()
            schedule.step()
            optimiser.zero_grad()
            n += 1
            if n % 5 == 0 or n == steps:
                print(f"step {n}/{steps} loss {total:.3f} {time.time() - started:.0f}s", flush=True)
    net.to(torch.bfloat16).save_pretrained(args.out)
    tokenizer.save_pretrained(args.out)


if __name__ == "__main__":
    main()
