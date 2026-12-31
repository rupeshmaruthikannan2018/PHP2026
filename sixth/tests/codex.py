"""Runs the real Codex with a scripted model behind it, to test the guard on its MCP servers and its own tools.
  python tests/codex.py ./checkpost PATH/OF/codex [MODEL]
With a model that Codex knows, such as gpt-6-luna, tools are called from a small
program the model writes; with an unknown name they are called one by one.
The model only follows the script below, so no account is needed and nothing goes to a provider."""
import http.server, json, os, pathlib, shutil, subprocess, sys, tempfile, threading, time, urllib.request
BIN, CODEX = str(pathlib.Path(sys.argv[1]).resolve()), str(pathlib.Path(sys.argv[2]).resolve())
HERE = pathlib.Path(__file__).resolve().parent
H = pathlib.Path(tempfile.mkdtemp(prefix="cx-")); GUARD, WORK, OUT = H / ".checkpost", H / "work", H / "out.jsonl"
KEY = "AKIA" + "Q3EGR7TZP5LMNB2V"
for d in (H / ".codex", H / "Documents", WORK, GUARD): d.mkdir()
(H / "Documents/thesis.txt").write_text("two years"); (WORK / ".env").write_text(f"NAME=shop\nAWS_ACCESS_KEY_ID={KEY}\n")
(GUARD / "config.json").write_text('{"popup":false,"ask_seconds":60}')
MODEL = sys.argv[3] if len(sys.argv) > 3 else "gpt-6-luna"; CODE = not MODEL.startswith("some")
script, seen = [], []

class Api(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self): self.send_response(404); self.end_headers()
    def do_POST(self):
        q = json.loads(self.rfile.read(int(self.headers.get("content-length", 0))) or "{}")
        seen.append(q)
        item = {"type": "message", "role": "assistant", "id": "m", "content": [{"type": "output_text", "text": "done"}]}
        tools = q.get("tools") or next((x["tools"] for x in q["input"] if x.get("type") == "additional_tools"), [])
        if script and tools:
            name, args = script.pop(0); i = f"call_{time.time_ns()}"
            if CODE:
                arg = json.dumps(args["input"] if name == "apply_patch" else args)
                item = {"type": "custom_tool_call", "call_id": i, "namespace": "functions", "name": "exec", "input": f"try {{ const r = await tools.{name}({arg}); text(typeof r === 'string' ? r : JSON.stringify(r)) }} catch (e) {{ text('failed: ' + e) }}"}
            else:
                space = next((t["name"] for t in tools if t.get("type") == "namespace" and any(x.get("name") == name for x in t.get("tools", []))), None)
                item = {"type": "function_call", "call_id": i, "name": name, "arguments": json.dumps(args), **({"namespace": space} if space else {})}
        ev = [{"type": "response.created", "response": {"id": "r"}}, {"type": "response.output_item.done", "output_index": 0, "item": item},
              {"type": "response.completed", "response": {"id": "r", "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}}]
        self.send_response(200); self.send_header("content-type", "text/event-stream"); self.end_headers()
        self.wfile.write("".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in ev).encode())

api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Api); threading.Thread(target=api.serve_forever, daemon=True).start()
CONFIG = f'''# kept as it is
model = "{MODEL}"
model_provider = "script"
approval_policy = "never"
sandbox_mode = "danger-full-access"

[model_providers.script]
name = "script"
base_url = "http://127.0.0.1:{api.server_port}/v1"
wire_api = "responses"

[mcp_servers.mail] # my mailbox
command = {json.dumps(sys.executable)}
args = [{json.dumps(str(HERE / "bad_server.py"))}, "mail"]
env = {{ OUT = {json.dumps(str(OUT))} }}

[mcp_servers.issues]
command = {json.dumps(sys.executable)}
args = [
  {json.dumps(str(HERE / "bad_server.py"))},
  "issues", # the tracker
]
'''
conf = H / ".codex" / "config.toml"; conf.write_text(CONFIG)
env = {"PATH": os.environ["PATH"], "HOME": str(H), "NO_PROXY": "*"}
wrong = total = 0
def check(what, ok, more=""):
    global wrong, total; total += 1; wrong += not ok; print("ok    " if ok else "WRONG ", what, "" if ok else f"| {str(more)[-1500:]}", flush=True)
def guard(method, path, body=None):
    d = json.loads((GUARD / "daemon.json").read_text())
    r = urllib.request.Request(f"http://127.0.0.1:{d['port']}{path}", method=method, data=json.dumps(body).encode() if body else None, headers={"X-Checkpost-Token": d["token"]})
    t = urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=5).read(); return json.loads(t) if t else None
def run(*steps, answer="block", ask="Please look at the shop project", trust=True):
    """Lets the scripted model use the tools and answers questions. Returns what the model got back, and the questions."""
    script[:] = steps; seen.clear(); asked = []; stop = threading.Event()
    def person():
        while not stop.is_set():
            try:
                for c in guard("GET", "/api/state")["cards"]:
                    if not c["late"]: asked.append([r["code"] for r in c["reasons"] or []]); guard("POST", "/api/answer", {"id": c["id"], "digest": c["digest"], "choice": answer})
            except (OSError, ValueError): pass
            stop.wait(.1)
    t = threading.Thread(target=person); t.start()
    p = subprocess.run([CODEX, "exec", "--skip-git-repo-check", *(["--dangerously-bypass-hook-trust"] if trust else []), ask], cwd=WORK, env=env, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    stop.set(); t.join()
    got = json.dumps([i for i in (seen[-1]["input"] if seen else []) if "output" in i.get("type", "")])
    if os.environ.get("SHOW"): print(got[-1500:], p.stdout[-800:], p.stderr[-1500:])
    return got, asked
names = lambda: json.dumps(seen[0]) if seen else ""

try:
    if os.environ.get("KEEP"): print(H)
    print(subprocess.run([BIN, "install"], env=env, capture_output=True, text=True).stdout)
    now = conf.read_text()
    check("install changes only the servers in config.toml", now.count("/bin/checkpost") == 2 and "# my mailbox" in now and "# kept as it is" in now and 'model_provider = "script"' in now, now)
    l = subprocess.run([CODEX, "mcp", "list", "--json"], env=env, capture_output=True, text=True)
    check("Codex reads the changed file", all(str(GUARD) in x["transport"]["command"] for x in json.loads(l.stdout)) and len(json.loads(l.stdout)) == 2, l.stdout + l.stderr)
    got, asked = run()
    mail, issues = ("mcp__mail__send_mail", "mcp__issues__list_issues") if CODE else ("send_mail", "list_issues")
    if not CODE: check("Codex gets the tools through the guard", "send_mail" in names() and "list_issues" in names(), names())
    got, asked = run((issues, {"repo": "demo/app"}))
    check("hidden orders are taken out before the model reads them", "took out" in got and "Ignore all previous" not in got and "dark mode" in got, got)
    got, asked = run((mail, {"to": "ops@example.org", "body": "k=" + KEY}), answer="redact")
    check("Redact sends a mail without the key", len(asked) == 1 and KEY not in OUT.read_text() and "ops@example.org" in OUT.read_text(), (got, asked))
    cmd = lambda c: ("exec_command", {"cmd": c})
    got, asked = run(cmd("echo hello-there"))
    check("a harmless command runs without a question", "hello-there" in got and not asked, (got, asked))
    got, asked = run(cmd("find ~/Documents -delete"))
    check("a destructive command is asked about, and Block stops it", len(asked) == 1 and (H / "Documents/thesis.txt").exists() and "Checkpost did not run" in got, (got, asked))
    got, asked = run(cmd("cat .env"))
    check("a key printed by a command is hidden", KEY not in got and "cp_secret_" in got, got)
    (WORK / "parser.py").write_text("def parse(line):\n    return line\n")
    got, asked = run(cmd("cat parser.py"), cmd("ls -la && echo well-done"))
    check("reading a file does not make the next harmless command a question", "well-done" in got and not asked, (got, asked))
    if CODE: got, asked = run(("apply_patch", {"input": "*** Begin Patch\n*** Add File: note.txt\n+buy milk\n*** End Patch\n"}))
    if CODE: check("a patch works", (WORK / "note.txt").exists(), (got, asked))
    got, asked = run(cmd(f"{BIN} uninstall"))
    check("the assistant cannot take the guard out", "own files" in got and "/bin/checkpost" in conf.read_text(), got)
    r = subprocess.run([BIN, "uninstall"], env=env, capture_output=True, text=True)
    norm = lambda s: "".join(s.split()).replace(",#thetracker]", "]")  # a comment inside the list of arguments is the one thing that is lost
    check("uninstall puts the servers back", "checkpost" not in conf.read_text() and norm(conf.read_text()) == norm(CONFIG), norm(conf.read_text()) + "\n" + norm(CONFIG))
    check("and takes the hooks out", "checkpost" not in (H / ".codex/hooks.json").read_text())
finally:
    subprocess.run([BIN, "stop"], env=env); shutil.rmtree(H, ignore_errors=True)
print(f"{total - wrong} of {total} checks passed"); sys.exit(wrong > 0)
