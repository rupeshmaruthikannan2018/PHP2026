"""The official libraries must be content with the answers Faultline gives. Each test needs its library."""
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from faultline import Program, Store, record, replay
from faultline.listen import Recorder, make_handler
from faultline.dialects import ALL, spoken_at
from faultline.trace import text_of, tool_calls

SCHEMA = '{"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}'
PROGRAMS = {
    "openai chat": f'''
import json, openai
c, s = openai.OpenAI(), {SCHEMA}
m = [{{"role": "user", "content": "Weather?"}}]
t = [{{"type": "function", "function": {{"name": "weather", "description": "d", "parameters": s}}}}]
while True:
    r = c.chat.completions.create(model="m", messages=m, tools=t).choices[0].message
    m.append(r)
    if not r.tool_calls: break
    m += [{{"role": "tool", "tool_call_id": x.id, "content": "sun in " + json.loads(x.function.arguments)["city"]}} for x in r.tool_calls]
print(r.content)''',
    "openai chat stream": f'''
import json, openai
c, s = openai.OpenAI(), {SCHEMA}
m = [{{"role": "user", "content": "Weather?"}}]
t = [{{"type": "function", "function": {{"name": "weather", "description": "d", "parameters": s}}}}]
while True:
    with c.chat.completions.stream(model="m", messages=m, tools=t) as st:
        r = st.get_final_completion().choices[0].message
    m.append({{"role": "assistant", "content": r.content, **({{"tool_calls": [{{"id": x.id, "type": "function", "function": {{"name": x.function.name, "arguments": x.function.arguments}}}} for x in r.tool_calls]}} if r.tool_calls else {{}})}})
    if not r.tool_calls: break
    m += [{{"role": "tool", "tool_call_id": x.id, "content": "sun in " + json.loads(x.function.arguments)["city"]}} for x in r.tool_calls]
print(r.content)''',
    "openai responses stream": f'''
import json, openai
c, s = openai.OpenAI(), {SCHEMA}
t, new, last = [{{"type": "function", "name": "weather", "parameters": s, "strict": False}}], "Weather?", None
while True:
    with c.responses.stream(model="m", input=new, tools=t, **({{"previous_response_id": last}} if last else {{}})) as st:
        r = st.get_final_response()
    last, calls = r.id, [i for i in r.output if i.type == "function_call"]
    if not calls: break
    new = [{{"type": "function_call_output", "call_id": x.call_id, "output": "sun in " + json.loads(x.arguments)["city"]}} for x in calls]
print(r.output_text)''',
    "anthropic": f'''
import anthropic
c, s = anthropic.Anthropic(), {SCHEMA}
m = [{{"role": "user", "content": "Weather?"}}]
while True:
    r = c.messages.create(model="m", max_tokens=99, messages=m, tools=[{{"name": "weather", "input_schema": s}}])
    m.append({{"role": "assistant", "content": r.content}})
    if r.stop_reason != "tool_use": break
    m.append({{"role": "user", "content": [{{"type": "tool_result", "tool_use_id": b.id, "content": "sun in " + b.input["city"]}} for b in r.content if b.type == "tool_use"]}})
print(r.content[0].text)''',
    "anthropic stream": f'''
import anthropic
c, s = anthropic.Anthropic(), {SCHEMA}
m = [{{"role": "user", "content": "Weather?"}}]
while True:
    with c.messages.stream(model="m", max_tokens=99, messages=m, tools=[{{"name": "weather", "input_schema": s}}]) as st:
        r = st.get_final_message()
    m.append({{"role": "assistant", "content": r.content}})
    if r.stop_reason != "tool_use": break
    m.append({{"role": "user", "content": [{{"type": "tool_result", "tool_use_id": b.id, "content": "sun in " + b.input["city"]}} for b in r.content if b.type == "tool_use"]}})
print(r.content[0].text)''',
    "agents": '''
from agents import Agent, Runner, function_tool
@function_tool
def weather(city: str) -> str:
    "The weather in a city."
    return "sun in " + city
print(Runner.run_sync(Agent(name="w", instructions="Be kind.", tools=[weather], model="m"), "Weather?").final_output)''',
    "agents stream": '''
import asyncio
from agents import Agent, Runner, function_tool
@function_tool
def weather(city: str) -> str:
    "The weather in a city."
    return "sun in " + city
async def main():
    r = Runner.run_streamed(Agent(name="w", instructions="Be kind.", tools=[weather], model="m"), "Weather?")
    async for _ in r.stream_events(): pass
    print(r.final_output)
asyncio.run(main())''',
}


def model(messages, tools=None, seed=None, **_):
    found = [text_of(m) for m in messages if m["role"] == "tool"]
    if found:
        return {"role": "assistant", "content": " and ".join(found)}
    calls = [{"id": f"call_{i}", "type": "function", "function": {"name": "weather", "arguments": json.dumps({"city": c})}}
             for i, c in enumerate(["Erode", "Pune"])]
    return {"role": "assistant", "content": "Let me look.", "tool_calls": calls, "_tokens": 7, "_tokens_in": 70}


@pytest.fixture(params=PROGRAMS)
def script(request, tmp_path):
    pytest.importorskip(request.param.split()[0])
    path = tmp_path / "agent.py"
    path.write_text(PROGRAMS[request.param])
    return path


def good(run):
    assert run.reason == "" or not run.reason.startswith("the agent crashed"), run.reason
    assert [n for n, _ in tool_calls(run.steps[0].response)] == ["weather"] * 2
    assert [r.result for r in run.steps[0].results] == ["sun in Erode", "sun in Pune"]
    assert len(run.steps) == 2 and run.output == "sun in Erode and sun in Pune"


def test_a_library_is_recorded_and_repeated(script):
    agent = Program(f'"{sys.executable}" agent.py', str(script.parent), env={"OPENAI_AGENTS_DISABLE_TRACING": "1"}, timeout=60)
    task = {"question": "Weather?", "answer": "sun in Pune"}
    run = record(agent, task, model)
    good(run)
    assert run.passed and replay(agent, run, None, 2).passed


def test_listening_to_a_library(script, tmp_path):
    """The same programs, with a stand-in for the real service behind `faultline listen`."""
    class Service(BaseHTTPRequestHandler):
        said: dict = {}

        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            dialect = spoken_at(self.path)
            assert dialect in ALL
            messages, tools, _ = dialect.read(body, self.said.get(body.get("previous_response_id")))
            reply = {k: v for k, v in model(messages, tools).items() if not k.startswith("_")}
            number = len(self.said) + 1
            self.said[f"resp_{number}"] = [*messages, reply]
            answer = dialect.write(reply, body, number, (70, 7))
            stream = bool(body.get("stream"))
            data = "".join((f"event: {k}\n" if k else "") + f"data: {d if isinstance(d, str) else json.dumps(d)}\n\n" for k, d in dialect.pieces(answer, body)) if stream else json.dumps(answer)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
            self.end_headers()
            self.wfile.write(data.encode())

    store = Store(tmp_path / "runs.db")
    service = ThreadingHTTPServer(("127.0.0.1", 0), Service)
    listener = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Recorder(store), f"http://127.0.0.1:{service.server_address[1]}/v1"))
    for server in (service, listener):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        address = f"http://127.0.0.1:{listener.server_address[1]}"
        agent = Program(f'"{sys.executable}" agent.py', str(script.parent), timeout=60, isolation="off", env={
            "OPENAI_BASE_URL": address + "/v1", "ANTHROPIC_BASE_URL": address, "OPENAI_AGENTS_DISABLE_TRACING": "1"})
        assert "sun in Pune" in record(agent, {"answer": "sun in Pune"}, None).output
    finally:
        for server in (service, listener):
            server.shutdown()
            server.server_close()
    rows = store.list()
    assert len(rows) == 1
    run = store.get(rows[0]["id"])
    good(run)
    if "completions.stream" not in script.read_text():  # that service only counts tokens in a stream when asked to
        assert run.steps[0].tokens_in == 70
