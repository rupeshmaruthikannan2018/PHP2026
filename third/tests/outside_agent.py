"""An agent that knows nothing about Faultline: plain HTTP, its own loop, its own tools on real files.

usage: outside_agent.py DIALECT TASK. It talks to its model in one of three ways.
"""
import json
import os
import sys
import time
import urllib.request

WAY, TASK = sys.argv[1], sys.argv[2]
STREAM = WAY.endswith("+stream")
WAY = WAY.removesuffix("+stream")
SCHEMA = {"type": "object", "properties": {"path": {"type": "string"}, "text": {"type": "string"}}, "required": ["path"]}
RULES = f"You work in {os.getcwd()}. Write the total into total.txt."


def post(url, body):
    request = urllib.request.Request(url, json.dumps({**body, "stream": STREAM}).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(request) as reply:
        raw = reply.read().decode()
    if not STREAM:
        return json.loads(raw)
    return [json.loads(line[5:]) for line in raw.splitlines() if line.startswith("data:") and "[DONE]" not in line]


def tool(name, args):
    started = time.perf_counter()
    try:
        if name == "read":
            out = open(args["path"]).read()
        elif name == "write":
            open(args["path"], "w").write(args["text"])
            out = "saved"
        else:
            out = "there is no such tool"
    except OSError as err:
        out = str(err)
    return f"{out}\ntook {time.perf_counter() - started:.6f} s"


def chat():
    messages = [{"role": "system", "content": RULES}, {"role": "user", "content": TASK}]
    tools = [{"type": "function", "function": {"name": n, "description": n, "parameters": SCHEMA}} for n in ("read", "write")]
    while True:
        answer = post(os.environ["OPENAI_BASE_URL"] + "/chat/completions", {"model": "m", "messages": messages, "tools": tools, "temperature": 0.1})
        said = answer[0]["choices"][0]["delta"] if STREAM else answer["choices"][0]["message"]
        messages.append({"role": "assistant", "content": said["content"], **({"tool_calls": said["tool_calls"]} if said.get("tool_calls") else {})})
        if not said.get("tool_calls"):
            return said["content"]
        for c in said["tool_calls"]:
            messages.append({"role": "tool", "tool_call_id": c["id"], "content": tool(c["function"]["name"], json.loads(c["function"]["arguments"]))})


def responses():
    tools = [{"type": "function", "name": n, "description": n, "parameters": SCHEMA} for n in ("read", "write")]
    new, last = TASK, None
    while True:
        answer = post(os.environ["OPENAI_BASE_URL"] + "/responses", {"model": "m", "instructions": RULES, "input": new, "tools": tools, "previous_response_id": last})
        answer = answer[-1]["response"] if STREAM else answer
        last, calls = answer["id"], [i for i in answer["output"] if i["type"] == "function_call"]
        if not calls:
            return answer["output"][0]["content"][0]["text"]
        new = [{"type": "function_call_output", "call_id": c["call_id"], "output": tool(c["name"], json.loads(c["arguments"]))} for c in calls]


def messages():
    talk = [{"role": "user", "content": TASK}]
    tools = [{"name": n, "description": n, "input_schema": SCHEMA} for n in ("read", "write")]
    while True:
        answer = post(os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages", {"model": "m", "system": RULES, "messages": talk, "tools": tools, "max_tokens": 300})
        if STREAM:
            blocks = [dict(e["content_block"]) for e in answer if e["type"] == "content_block_start"]
            for e in answer:
                if e["type"] == "content_block_delta":
                    d = e["delta"]
                    blocks[e["index"]].update({"text": d["text"]} if "text" in d else {"input": json.loads(d["partial_json"])})
        else:
            blocks = answer["content"]
        talk.append({"role": "assistant", "content": blocks})
        calls = [b for b in blocks if b["type"] == "tool_use"]
        if not calls:
            return blocks[0]["text"]
        talk.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": c["id"], "content": tool(c["name"], c["input"])} for c in calls]})


print({"chat": chat, "responses": responses, "messages": messages}[WAY]())
