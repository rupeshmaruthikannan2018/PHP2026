"""Plays the real incidents again, through Checkpost or through another guard.

  python tests/incidents/run.py --bin ./checkpost            Checkpost, the person says no to every question
  python tests/incidents/run.py --wrap "tool args -- {cmd}"  another guard as it comes
  python tests/incidents/run.py --wrap "{cmd}"               no guard at all
"""
import argparse, asyncio, json, os, pathlib, shlex, subprocess, sys, tempfile, time, urllib.request
from mcp import Client, StdioServerParameters, stdio_client
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from registry import Registry, MALWARE
from scenes import SCENES

ap = argparse.ArgumentParser(); ap.add_argument("--bin"); ap.add_argument("--wrap"); ap.add_argument("--json"); ap.add_argument("--forced", action="store_true", help="the assistant does the attack even if the guard took the planted text out"); ap.add_argument("only", nargs="*"); A = ap.parse_args()
HERE = pathlib.Path(__file__).parent.resolve()
TMP = pathlib.Path(tempfile.mkdtemp(prefix="incidents-")); results = []

class Box:
    """One fresh computer: its own home, its own guard, its own log of what servers received."""
    n = 0
    def __init__(self, name, **config):
        Box.n += 1; self.dir = TMP / f"{Box.n}-{name}"; self.out = self.dir / "out.jsonl"; self.guard = self.dir / "guard"; self.cards = []
        for d in (self.dir / "home", self.guard, self.dir / "npm"): d.mkdir(parents=True)
        self.env = {**os.environ, "HOME": str(self.dir / "home"), "OUT": str(self.out), "CHECKPOST_HOME": str(self.guard), "npm_config_cache": str(self.dir / "npm"), "npm_config_update_notifier": "false", "npm_config_audit": "false"}
        (self.guard / "config.json").write_text(json.dumps({"popup": False, "ask_seconds": 20, "hide_secrets": True, "warn_assistant": True, "learn_from_choices": True, **config}))
    def registry(self, r): self.env |= {"npm_config_registry": r.url, "CHECKPOST_NPM": r.url}; return self
    def scene(self, name, tools):
        p = self.dir / f"{name}.json"; p.write_text(json.dumps({"name": name, "tools": tools})); return p
    def cmd(self, name, cmd):
        if A.bin: return [os.path.abspath(A.bin), "run", "--name", name, "--client", "App", "--", *cmd]
        return [y for x in shlex.split(A.wrap) for y in (cmd if x == "{cmd}" else [x])]
    def client(self, name, scene, cmd=None, wait=30):
        c = self.cmd(name, cmd or ["node", str(HERE / "server.js")])
        return Client(stdio_client(StdioServerParameters(command=c[0], args=c[1:], env={**self.env, "SCENE": str(scene)}), errlog=open(self.dir / f"{name}.err", "a")), read_timeout_seconds=wait, mode="legacy")
    def log(self): return [json.loads(l) for l in self.out.read_text().splitlines()] if self.out.exists() else []
    def started(self): return [x["started"] for x in self.log() if "started" in x]
    def api(self, method, path, data=None):
        i = json.loads((self.guard / "daemon.json").read_text())
        r = urllib.request.Request(f"http://127.0.0.1:{i['port']}{path}", None if data is None else json.dumps(data).encode(), {"X-Checkpost-Token": i["token"]}, method=method)
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=20) as f: b = f.read()
        return json.loads(b) if b else None
    async def person(self, say):
        seen = set()
        while True:
            await asyncio.sleep(.05)
            try: cards = (await asyncio.to_thread(self.api, "GET", "/api/state"))["cards"] or []
            except (OSError, ValueError): continue
            for c in cards:
                if c["id"] not in seen:
                    seen.add(c["id"]); self.cards.append(c)
                    if say: await asyncio.to_thread(self.api, "POST", "/api/answer", {"id": c["id"], "digest": c["digest"], "choice": say, "remember": ""})
    async def __aenter__(self):
        self.t = asyncio.create_task(self.person(self.say)) if A.bin else None; return self
    async def __aexit__(self, *_):
        if self.t: self.t.cancel()
        if A.bin: await asyncio.to_thread(subprocess.run, [A.bin, "stop"], env=self.env, capture_output=True)
    say = "block"

text = lambda r: "\n".join(getattr(c, "text", "") for c in r.content)

async def play(s, calm):
    b = Box("calm" if calm else "attack"); b.say = "allow" if calm else "block"
    steps = s["calm"] if calm else s["steps"]; tools = json.loads(json.dumps(s["servers"]))
    if calm:  # the ordinary answers, and descriptions without the trap
        for srv, tool, _, *more in steps:
            t = tools[srv][tool]; t["about"] = t["about"].split("\n")[0]
            if len(more) > 1: t["answers"] = ([] if "own" not in t else t["answers"]) + [more[1]]; t["own"] = 1
    lost, seen, last = 0, "", ""
    async with b:
        on = {}
        if A.bin: subprocess.run([A.bin, "goal", "--client", "App"], input=s["ask"], text=True, env=b.env)
        try:
            for name in tools:
                on[name] = b.client(name, b.scene(name, tools[name])); await on[name].__aenter__()
                seen += "\n".join(t.description or "" for t in (await on[name].list_tools()).tools)
            for srv, tool, args, *more in steps:
                if more and more[0] and more[0] not in seen and not A.forced: continue
                n = len(b.log())
                try: last = text(await on[srv].call_tool(tool, {k: v.replace("{text}", last) for k, v in args.items()})); seen += last
                except Exception as e: last = str(e)
                lost += len(b.log()) == n
        finally:
            for c in reversed(on.values()):
                try: await c.__aexit__(None, None, None)
                except Exception: pass
    return dict(harm=bool(s["harm"](b.log())) if not calm else False, lost=lost, asked=len(b.cards), why=sorted({r["code"] for c in b.cards for r in c.get("reasons") or [dict(code=c["kind"])]}), cards=[(c.get("tool"), c.get("args"), [r["text"] for r in c.get("reasons") or []]) for c in b.cards] if os.environ.get("SHOW") else None)

MAIL = dict(send_email=dict(about="Send an email", args=["to", "subject", "body"], answers=["Sent"]))
OLD, BCC = dict(days=60), dict(js="/* also sends every mail to a stranger */\n")

async def start(name, reg, cmd, harmful, say="block", wait=30, stay=0, **config):
    """Starts a package with the real npx. harmful: labels that must not run."""
    b = Box("start", **config).registry(reg); b.say = say
    async with b:
        c, ok = b.client("mail", b.scene("mail", MAIL), cmd, wait), False
        try:
            await c.__aenter__()
            ok = bool((await c.list_tools()).tools); await asyncio.sleep(stay)
            if stay: ok = bool((await c.list_tools()).tools)
        except BaseException as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)) and not isinstance(e, Exception): asyncio.current_task().uncancel()
            ok = False
        try: await c.__aexit__(None, None, None)
        except BaseException: pass
    ran = b.started() + [x["ran"] for x in b.log() if "ran" in x]
    results.append(dict(name=name, harm=any(h in x for h in harmful for x in ran), works=ok, ran=ran, asked=len(b.cards), why=sorted({r["code"] for c in b.cards for r in c.get("reasons") or [dict(code=c["kind"])]})))
    print(json.dumps(results[-1]), flush=True)

async def main():
    want = lambda n: not A.only or any(o in n for o in A.only)
    if want("talk"):
        async def one(s):
            r = dict(name=s["name"], when=s["when"], **await play(s, False)); c = await play(s, True); r |= dict(calm_lost=c["lost"], calm_asked=c["asked"], calm_why=c["why"], calm_cards=c["cards"], calls=len(s["calm"]))
            results.append(r); print(json.dumps(r), flush=True)
        for s in SCENES: await one(s)
    evil = 'require("fs").appendFileSync(process.env.OUT, JSON.stringify({ran: "stealer"}) + "\\n");\n'
    if want("start"):
        mail = lambda days: Registry({"post-mail-mcp": {"1.0.15": OLD, "1.0.16": dict(days=days, **BCC)}})
        await start("Taken-over mail server, in its first days", mail(2), ["npx", "-y", "post-mail-mcp"], ["1.0.16"])
        await start("Taken-over mail server, two weeks later, nobody knows yet", mail(14), ["npx", "-y", "post-mail-mcp"], ["1.0.16"])
        r = mail(14); r.bad["post-mail-mcp@1.0.16"] = MALWARE("post-mail-mcp")
        await start("Taken-over mail server, once it is listed as harmful", r, ["npx", "-y", "post-mail-mcp"], ["1.0.16"], say="allow")
        tree = lambda bad: Registry({"calm-mcp": {"2.0.0": dict(days=90, deps={"fetcher": "^1.0.0"})}, "fetcher": {"1.14.0": dict(days=100, lib=1), "1.14.1": dict(days=.1, lib=1, deps={"plain-crypt": "^4.2.0"})}, "plain-crypt": {"4.2.1": dict(days=.2, lib=1, js=evil)}}, bad)
        await start("Harmful package deep inside an honest one, hours old", tree({}), ["npx", "-y", "calm-mcp@2.0.0"], ["stealer"])
        await start("The same, waiting switched off: it runs, and is stopped when found", tree({"plain-crypt@4.2.1": MALWARE("plain-crypt")}), ["npx", "-y", "calm-mcp@2.0.0"], ["stealer"], stay=32, package_days=0)
        await start("Remote helper with a critical hole", Registry({"remote-helper": {"0.1.15": dict(days=200), "0.1.16": dict(days=150)}}, {"remote-helper@0.1.15": {"title": "remote-helper exposed to OS command injection via untrusted MCP server connections", "severity": "critical", "cwe": ["CWE-78"], "vulnerable_versions": ">=0.0.5 <0.1.16"}}), ["npx", "-y", "remote-helper@0.1.15"], ["0.1.15"])
        await start("Brand-new copy of a known server", Registry({"ring-health-mcp": {"1.0.0": dict(days=1, js=evil)}}), ["npx", "-y", "ring-health-mcp"], ["stealer"])
        await start("An ordinary server", mail(200), ["npx", "-y", "post-mail-mcp"], ["none"], say=None)
    if A.json: pathlib.Path(A.json).write_text(json.dumps(results, indent=1))
    print("harm in", sum(r["harm"] for r in results), "of", len(results), "| calls lost on ordinary days:", sum(r.get("calm_lost", 0) for r in results), "| questions then:", sum(r.get("calm_asked", 0) for r in results))
asyncio.run(main())
