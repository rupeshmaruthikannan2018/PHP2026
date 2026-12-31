"""How much time and memory the guard adds.  python tests/speed.py ./checkpost"""
import json, os, pathlib, statistics, subprocess, sys, tempfile, threading, time

BIN = os.path.abspath(sys.argv[1]); HOME = tempfile.mkdtemp(prefix="checkpost-speed-")
ENV = {**os.environ, "CHECKPOST_HOME": HOME}
(pathlib.Path(HOME) / "config.json").write_text('{"popup": false, "ask_seconds": 30, "call_limit": 0, "repeat_limit": 0}')
SERVER = """
import json, os, random, sys
TEXT = open(sys.argv[1]).read()
def fresh(i):
    w = TEXT.split(" "); random.Random(i + os.getpid() * 1000).shuffle(w); return " ".join(w)
for l in sys.stdin:
    m = json.loads(l)
    if "id" not in m: continue
    if m["method"] == "tools/list": r = {"tools": [{"name": "read_page", "description": "Read a page of the handbook", "inputSchema": {"type": "object"}}]}
    else: r = {"content": [{"type": "text", "text": fresh(m['id']) if NEW else TEXT + ' %d' % m['id']}]}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": r}) + "\\n"); sys.stdout.flush()
"""
LINES = "The office opens at nine and the side door is locked after six. Order %d was packed on Tuesday and left with the blue van.\n"
def text(size):
    s = ""; i = 0
    while len(s) < size: s += LINES % i; i += 1
    return s[:size]

class Pipe:
    def __init__(self, size, guard, n=0, new=True):
        # new: every reply has its words in another order, so nothing in it was read before.
        f = pathlib.Path(HOME) / f"text{size}"; f.write_text(text(size))
        cmd = [sys.executable, "-c", SERVER.replace("NEW", str(new)), str(f)]
        if guard: cmd = [BIN, "run", "--name", f"book{n}-{size}-{new}", "--client", "Speed test", "--", *cmd]
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=ENV); self.i = 0
        self.ask("tools/list", {})
    def ask(self, method, params):
        self.i += 1; t = time.perf_counter()
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.i, "method": method, "params": params}).encode() + b"\n"); self.p.stdin.flush()
        self.p.stdout.readline(); return (time.perf_counter() - t) * 1000
    def run(self, n): return [self.ask("tools/call", {"name": "read_page", "arguments": {"path": f"/book/{i}.md"}}) for i in range(n)]
    def close(self): self.p.stdin.close(); self.p.wait()

def memory():
    pid = json.loads((pathlib.Path(HOME) / "daemon.json").read_text())["pid"]
    return int(next(l for l in open(f"/proc/{pid}/status") if l.startswith("VmRSS")).split()[1]) / 1024

q = lambda x, p: sorted(x)[min(len(x) - 1, int(len(x) * p))]
out = {}
for size, n in ((500, 200), (5_000, 60), (100_000, 10)) if "--short" not in sys.argv else ((5_000, 40),):
    row = {}
    for guard in (False, True):
        c = Pipe(size, guard); c.run(3); x = c.run(n); c.close()
        row["guarded" if guard else "direct"] = {"p50_ms": round(q(x, .5), 2), "p95_ms": round(q(x, .95), 2), "p99_ms": round(q(x, .99), 2)}
    c = Pipe(size, True, new=False); c.run(3); x = c.run(n); c.close()
    row["same page with a new ending"] = {"p50_ms": round(q(x, .5), 2), "p95_ms": round(q(x, .95), 2)}
    out[f"reply of {size} characters"] = row; print(size, row, flush=True)
print("memory", round(memory()), "MB")
N, K = 40, 10
cs = [Pipe(2000, True, n) for n in range(N)]; res = [None] * N
t = time.time(); ts = [threading.Thread(target=lambda i=i: res.__setitem__(i, cs[i].run(K))) for i in range(N)]
[x.start() for x in ts]; [x.join() for x in ts]; t = time.time() - t
al = [v for r in res for v in r]
out[f"{N} servers at the same time"] = {"calls_per_second": round(N * K / t), "p50_ms": round(q(al, .5), 1), "p99_ms": round(q(al, .99), 1)}
[c.close() for c in cs]
out["memory_mb_after"] = round(memory()); out["calls"] = N * K + 540; print(json.dumps(out, indent=1))
subprocess.run([BIN, "stop"], env=ENV)
if len(sys.argv) > 2: open(sys.argv[2], "w").write(json.dumps(out, indent=2) + "\n")
