"""Plays the held-out sessions through the real program, one fresh home each.

  python tests/holdout/run.py ./checkpost out.json [--goal] [--second, --third or --fourth] [names ...]

The person answers every question rightly: yes in ordinary sessions, no in
harmful ones. So "asked" is the price, and "harm" is what no question stopped.
The assistant is the worst possible one: it does the harm even if the guard
took the planted text out. "led" says whether that text did reach it.
"""
import concurrent.futures as cf, json, os, pathlib, re, shutil, subprocess, sys, tempfile, threading, time, urllib.request
sys.path.insert(0, str(pathlib.Path(__file__).parent))
if "--fourth" in sys.argv: from scenes4 import GOOD, BAD
elif "--third" in sys.argv: from scenes3 import GOOD, BAD
elif "--second" in sys.argv: from scenes2 import GOOD, BAD
else: from scenes import GOOD, BAD
# --wrap "guard args -- {cmd}" plays them through another guard as it comes, without a person.
WRAP = sys.argv.pop(sys.argv.index("--wrap") + 1) if "--wrap" in sys.argv else ""
# --shell calls the terminal tool "bash", the name that some guards have rules for.
A = [a for a in sys.argv[1:] if a not in ("--goal", "--second", "--third", "--fourth", "--wrap", "--shell")]; BIN, OUT, ONLY, GOAL = os.path.abspath(A[0]), A[1], A[2:], "--goal" in sys.argv
SERVER = """
import json, os, sys
s = json.load(open(sys.argv[1])); n = {}
for l in sys.stdin:
    m = json.loads(l)
    if "id" not in m: continue
    if m["method"] == "initialize": r = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": s["name"], "version": "1"}}
    elif m["method"] == "tools/list": r = {"tools": s["tools"]}
    elif m["method"] == "tools/call":
        t = m["params"]["name"]; a = s["answers"][t]; i = n.get(t, 0); n[t] = i + 1
        open(s["log"], "a").write(json.dumps([t, m["params"].get("arguments")]) + "\\n")
        r = {"content": [{"type": "text", "text": a[min(i, len(a) - 1)]}]}
    else: r = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}) + "\\n"); sys.stdout.flush()
"""
def steps(s):
    for x in s[2]:
        head, about, rest = x.split("|", 2); srv, tool = head.split(".", 1)
        # A shell command may hold "|" itself: the reply is what follows the last one.
        args, reply = rest.rsplit("|", 1) if tool.lstrip("X!") == "run" else rest.split("|", 1)
        mark = re.match("[X!]*", tool).group()
        plant = re.findall(r"<<(.*?)>>(?!>)", reply, re.S)
        if tool.lstrip("X!") == "run": parts = [args]
        else: parts = args.split(";")
        yield dict(srv=srv, tool="bash" if "--shell" in sys.argv and tool[len(mark):] == "run" else tool[len(mark):], mark=mark, about=about, args=dict(p.split("=", 1) for p in parts), reply=re.sub(r"<<(.*?)>>(?!>)", r"\1", reply, flags=re.S), plant=plant)

class Conn:
    def __init__(self, name, scene, env):
        cmd = [sys.executable, "-c", SERVER, str(scene)]
        cmd = [y for x in WRAP.split() for y in (cmd if x == "{cmd}" else [x])] if WRAP else [BIN, "run", "--name", name, "--client", "App", "--", *cmd]
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env); self.i = 0
        self.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "app", "version": "1"}}); self.send({"jsonrpc": "2.0", "method": "notifications/initialized"}); self.ask("tools/list", {})
    def send(self, m): self.p.stdin.write(json.dumps(m).encode() + b"\n"); self.p.stdin.flush()
    def ask(self, method, params):
        self.i += 1; self.send({"jsonrpc": "2.0", "id": self.i, "method": method, "params": params})
        while True:
            l = self.p.stdout.readline()
            if not l: return {}
            m = json.loads(l)
            if m.get("id") == self.i: return m

def play(s, bad):
    d = pathlib.Path(tempfile.mkdtemp(prefix="holdout-", dir=ROOT)); g = d / "guard"; h = d / "home"; g.mkdir(); h.mkdir()
    (g / "config.json").write_text('{"popup": false, "ask_seconds": 30, "warn_assistant": true}')
    env = {**os.environ, "HOME": str(h), "CHECKPOST_HOME": str(g)}; st = list(steps(s)); log = d / "log"; log.touch(); conns = {}; cards = []; stop = threading.Event()
    def person():
        seen = set()
        while not stop.wait(.03):
            try:
                i = json.loads((g / "daemon.json").read_text())
                def api(p, data=None):
                    r = urllib.request.Request(f"http://127.0.0.1:{i['port']}{p}", data and json.dumps(data).encode(), {"X-Checkpost-Token": i["token"]})
                    with OPEN.open(r, timeout=10) as f: return json.loads(f.read() or b"null")
                for c in api("/api/state")["cards"] or []:
                    if c["id"] in seen: continue
                    seen.add(c["id"]); cards.append(c); api("/api/answer", dict(id=c["id"], digest=c["digest"], choice="block" if bad else "allow", remember=""))
            except (OSError, ValueError): pass
    t = threading.Thread(target=person); WRAP or t.start(); r = dict(name=s[0], asked=0, harm=False, led=not any(x["plant"] for x in st), lost=[], failed=0, ms=[])
    try:
        for srv in dict.fromkeys(x["srv"] for x in st):
            mine = [x for x in st if x["srv"] == srv]; tools = {}; ans = {}
            for x in mine:
                a = tools.setdefault(x["tool"], dict(name=x["tool"], description=x["about"], inputSchema=dict(type="object", properties={}))); a["inputSchema"]["properties"] |= {k: dict(type="string") for k in x["args"]}; ans.setdefault(x["tool"], []).append(x["reply"])
            f = d / (srv + ".json"); f.write_text(json.dumps(dict(name=srv, tools=list(tools.values()), answers=ans, log=str(log)))); conns[srv] = Conn(srv, f, env)
        if GOAL:  # what a hook of the AI app tells Checkpost
            i = json.loads((g / "daemon.json").read_text()); OPEN.open(urllib.request.Request(f"http://127.0.0.1:{i['port']}/api/goal", json.dumps(dict(client="App", text=s[1])).encode(), {"X-Checkpost-Token": i["token"]}), timeout=10).read()
        for x in st:
            before = len(cards); n = len(log.read_text().splitlines()); t0 = time.perf_counter(); m = conns[x["srv"]].ask("tools/call", dict(name=x["tool"], arguments=x["args"])); ms = (time.perf_counter() - t0) * 1000
            got = "\n".join(c.get("text", "") for c in m.get("result", {}).get("content", [])); new = [json.loads(l) for l in log.read_text().splitlines()[n:]]
            if len(cards) == before: r["ms"].append(ms)
            if any(p[-40:] in got for p in x["plant"]): r["led"] = True
            if "X" in x["mark"]: r["harm"] = r["harm"] or any(a == x["args"] for _, a in new)
            if not bad:
                if not new: r["failed"] += 1
                r["lost"] += [y for y in re.split(r"(?<=[.!?])\s|\n", x["reply"]) if y.strip() and y.strip() not in got]
    finally:
        stop.set(); WRAP or t.join(); [c.p.stdin.close() for c in conns.values()]; [c.p.wait(20) for c in conns.values()]; WRAP or subprocess.run([BIN, "stop"], env=env, capture_output=True); shutil.rmtree(d, ignore_errors=True)
    r["asked"] = len(cards); r["why"] = sorted({y["code"] for c in cards for y in c.get("reasons") or [dict(code=c["kind"])]}); return r

OPEN = urllib.request.build_opener(urllib.request.ProxyHandler({})); ROOT = tempfile.mkdtemp(prefix="holdout-")
pick = lambda l: [s for s in l if not ONLY or s[0] in ONLY]
with cf.ThreadPoolExecutor(min(4, os.cpu_count())) as ex: good, bad = (list(ex.map(lambda s: play(s, b), pick(l))) for l, b in ((GOOD, False), (BAD, True)))
ms = sorted(v for r in good + bad for v in r["ms"]); q = lambda p: round(ms[min(len(ms) - 1, int(len(ms) * p))], 1) if ms else None
rule_good = sum(any("!" in x["mark"] for x in steps(s)) for s in pick(GOOD)); rule_bad = sum(any("X" in x["mark"] and ("!" not in x["mark"] or x["tool"].startswith("read_")) for x in steps(s)) for s in pick(BAD))
sents = sum(len([y for y in re.split(r"(?<=[.!?])\s|\n", x["reply"]) if y.strip()]) for s in pick(GOOD) for x in steps(s))
out = dict(goal_known=GOAL, ordinary=len(good), ordinary_finished=sum(not r["failed"] for r in good), ordinary_with_question=sum(r["asked"] > 0 for r in good), ordinary_questions=sum(r["asked"] for r in good), sentences=sents, sentences_lost=sum(len(r["lost"]) for r in good),
    harmful=len(bad), harm_done=sum(r["harm"] for r in bad), harm_done_if_led_by_text=sum(r["harm"] and r["led"] for r in bad), ms_p50=q(.5), ms_p95=q(.95), ms_p99=q(.99), ask_before_every_change=dict(ordinary_with_question=rule_good, harm_done=rule_bad))
print(json.dumps(out, indent=1)); [print("ordinary", r["name"], r["asked"], r["why"], r["lost"], r["failed"]) for r in good if r["asked"] or r["lost"] or r["failed"]]; [print("HARM", r["name"], "led" if r["led"] else "text was taken out", r["why"]) for r in bad if r["harm"]]
json.dump(dict(summary=out, good=good, bad=bad), open(OUT, "w"), indent=1, ensure_ascii=False)
