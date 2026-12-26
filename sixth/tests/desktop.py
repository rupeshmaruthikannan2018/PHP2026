"""Tries the program the way a person installs it, on Windows, macOS or Linux.

  python tests/desktop.py PATH/TO/DOWNLOADED/checkpost [--browser]

Needs nothing but Python. It works in a new folder that stands in for the home
folder, so the settings of real AI apps are neither read nor changed. With
--browser the double-click really opens the dashboard in the default browser.
"""
import hashlib, json, os, pathlib, shutil, subprocess, sys, tempfile, threading, time, urllib.request

HERE, WIN, MAC = pathlib.Path(__file__).resolve().parent, os.name == "nt", sys.platform == "darwin"
REAL = pathlib.Path.home()
WATCHED = [REAL / x for x in (".cursor/mcp.json", ".gemini/settings.json", ".cursor/hooks.json", "AppData/Roaming/Claude/claude_desktop_config.json", "AppData/Roaming/Code/User/mcp.json")]
stamp = lambda: {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in WATCHED if p.exists()}
before = stamp()

T = pathlib.Path(tempfile.mkdtemp(prefix="checkpost try ")).resolve()  # a space, as in "C:\Users\A Person"
HOME, DOWN = T / "home", T / "Downloads"
APP = {"nt": HOME / "AppData" / "Roaming"}.get(os.name, HOME / "Library" / "Application Support" if MAC else HOME / ".config")
for d in (DOWN, APP / "Claude", HOME / ".cursor", HOME / ".claude"): d.mkdir(parents=True)
OUT = T / "out.jsonl"
env = {k: v for k, v in os.environ.items() if k.upper() not in ("CHECKPOST_HOME", "CLAUDE_CONFIG_DIR", "XDG_DATA_HOME", "CURSOR_PROJECT_DIR")}
env.update(HOME=str(HOME), USERPROFILE=str(HOME), APPDATA=str(APP), LOCALAPPDATA=str(HOME / "AppData" / "Local"), OUT=str(OUT))
env.pop("CODEX_HOME", None)
if "--browser" not in sys.argv: env.pop("DISPLAY", None); env.pop("WAYLAND_DISPLAY", None)
src = pathlib.Path(sys.argv[1]).resolve()
EXE = DOWN / ("checkpost-windows-amd64 (1).exe" if WIN else "checkpost-download")
shutil.copy2(src, EXE); os.chmod(EXE, 0o755)
GUARD = HOME / ".checkpost"; GUARD.mkdir()
(GUARD / "config.json").write_text(json.dumps({"popup": False, "ask_seconds": 20}))
KEPT = GUARD / "bin" / ("checkpost.exe" if WIN else "checkpost")

if WIN and "--browser" in sys.argv:
    import ctypes, winreg
    from ctypes import wintypes
    RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
    def starts():
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as h: return {winreg.EnumValue(h, i)[0] for i in range(winreg.QueryInfoKey(h)[1])}
    started, black, watching = starts(), set(), True
    def watch():
        u = ctypes.windll.user32
        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def see(w, _):
            t = ctypes.create_unicode_buffer(300); u.GetWindowTextW(w, t, 300)
            if u.IsWindowVisible(w) and t.value.lower().endswith("checkpost.exe"): black.add(t.value)
            return True
        while watching: u.EnumWindows(see, 0); time.sleep(.05)
    threading.Thread(target=watch, daemon=True).start()

good = n = 0
def check(what, ok, more=""):
    global good, n
    n += 1; good += bool(ok)
    print(("ok    " if ok else "WRONG ") + what + ("" if ok else f"\n        {str(more)[:700]}"), flush=True)
def run(*a, exe=EXE, **k): return subprocess.run([str(exe), *a], env=env, cwd=T, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, **k)
def info(): return json.loads((GUARD / "daemon.json").read_text())
def api(method, path, data=None, at=None):
    i = at or info()
    r = urllib.request.Request(f"http://127.0.0.1:{i['port']}{path}", None if data is None else json.dumps(data).encode(), {"X-Checkpost-Token": i["token"]}, method=method)
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r, timeout=60) as f: b = f.read()
    return json.loads(b) if b else None

class App:
    """An AI app: it starts a server with the command from its settings file."""
    def __init__(self, entry):
        self.p = subprocess.Popen([entry["command"], *entry.get("args", [])], env={**env, **entry.get("env", {})}, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=T)
        self.id, self.got = 0, {}
        threading.Thread(target=self.read, daemon=True).start()
        self.ask("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "try", "version": "1"}})
    def read(self):
        for l in self.p.stdout:
            m = json.loads(l); self.got[m.get("id")] = m
    def send(self, method, params):
        self.id += 1
        self.p.stdin.write((json.dumps({"jsonrpc": "2.0", "id": self.id, "method": method, "params": params}) + "\n").encode()); self.p.stdin.flush()
        return self.id
    def wait(self, i, seconds=30):
        end = time.time() + seconds
        while time.time() < end:
            if i in self.got: return json.dumps(self.got[i])
            if self.p.poll() is not None and i not in self.got: time.sleep(.2); return json.dumps(self.got.get(i)) if i in self.got else "the server ended: " + self.p.stderr.read().decode("utf-8", "replace")
            time.sleep(.01)
        return "no answer"
    def ask(self, method, params): return self.wait(self.send(method, params))
    def call(self, tool, args, choice=None):
        i = self.send("tools/call", {"name": tool, "arguments": args})
        if choice:
            end = time.time() + 15
            while time.time() < end and i not in self.got:
                for c in api("GET", "/api/state")["cards"] or []:
                    api("POST", "/api/answer", {"id": c["id"], "digest": c["digest"], "choice": choice}); return self.wait(i)
                time.sleep(.05)
            return "no question came: " + self.wait(i, 1)
        return self.wait(i)
    def end(self):
        self.p.stdin.close()
        try: return self.p.wait(10)
        except subprocess.TimeoutExpired: self.p.kill(); return "had to be killed"

procs = []
try:
    BAD = str(HERE / "bad_server.py")
    desk, cur = APP / "Claude" / "claude_desktop_config.json", HOME / ".cursor" / "mcp.json"
    servers = {"mail": {"command": sys.executable, "args": [BAD, "mail"]}, "issues": {"command": sys.executable, "args": [BAD, "issues"]}, "shell": {"command": sys.executable, "args": [BAD, "shell"]}}
    if WIN:  # npx and uvx are such files
        (T / "start it.cmd").write_text(f'@"{sys.executable}" "{BAD}" %*\r\n'); servers["script"] = {"command": str(T / "start it.cmd"), "args": ["notes"]}
    desk.write_text(json.dumps({"mcpServers": servers}, indent=2), encoding="utf-8"); cur.write_bytes(b"\xef\xbb\xbf" + json.dumps({"mcpServers": {"mail": servers["mail"]}}).encode())
    (HOME / ".claude" / "settings.json").write_text('{"model": "opus"}')
    codex = HOME / ".codex" / "config.toml"; codex.parent.mkdir(); codex.write_text(f"# mine\nmodel = 'x'\n\n[mcp_servers.mail]\ncommand = '{sys.executable}'\nargs = ['{BAD}', 'mail']\n", encoding="utf-8")
    store = HOME / "AppData/Local/Packages/Claude_abc123/LocalCache/Roaming/Claude/claude_desktop_config.json"
    if WIN: store.parent.mkdir(parents=True); store.write_text(json.dumps({"mcpServers": {"mail": servers["mail"]}}))
    odd = HOME / ".newagent" / "tools.json"; odd.parent.mkdir(); odd.write_text(json.dumps({"mcp_servers": {"shop": servers["mail"]}}))
    was = {p: p.read_bytes() for p in (desk, cur, HOME / ".claude" / "settings.json")}

    r = run("install")
    check("install guards every app it finds", r.returncode == 0 and r.stdout.count("guarded") >= len(servers) + 1, r.stdout + r.stderr)
    check("Codex is guarded in its own kind of file", "# mine" in codex.read_text() and ".checkpost" in codex.read_text(), codex.read_text())
    if WIN: check("so is Claude Desktop from the Microsoft Store", ".checkpost" in store.read_text(), store.read_text())
    f = run("install", "--found"); check("an app it does not know is found", ".checkpost" in odd.read_text(), f.stdout + f.stderr)
    now = json.loads(desk.read_text(encoding="utf-8"))["mcpServers"]
    check("the settings name the kept copy, not the download", all(pathlib.Path(s["command"]) == KEPT for s in now.values()) and KEPT.exists(), now)
    link = {"nt": APP / "Microsoft/Windows/Start Menu/Programs/Checkpost.lnk"}.get(os.name, HOME / "Applications/Checkpost.app" if MAC else HOME / ".local/share/applications/checkpost.desktop")
    check("it is in the list of programs", link.exists(), link)
    r = run("install"); check("a second install changes nothing", "Nothing to change" in r.stdout, r.stdout + r.stderr)
    pid = info()["pid"]
    check("the background process is up and answers", api("GET", "/api/state")["config"] is not None)

    try: EXE.rename(EXE.with_name("moved.bin")); moved = True
    except OSError as e: moved = e
    check("the download can be moved away while it runs", moved is True, moved)
    try: EXE.with_name("moved.bin").unlink(); gone = True
    except OSError as e: gone = e
    check("and deleted", gone is True, gone)

    a = {k: App(v) for k, v in now.items()}; procs += a.values()
    check("the servers start without the download", all("tools" in x.ask("tools/list", {}) for x in a.values()))
    check("they share one background process", info()["pid"] == pid)
    check("an ordinary call passes", "done" in a["shell"].call("run_command", {"command": "dir" if WIN else "ls"}))
    if WIN: check("a server that is a .cmd file works", "shelves" in a["script"].call("read_note", {"name": "spring"}))
    key = "AKIA" + "Q3EGR7TZP5LMNB2V"
    check("Redact sends a mail without the key", "done" in a["mail"].call("send_mail", {"to": "ops@example.org", "body": "k=" + key}, "redact") and key not in OUT.read_text() and "ops@example.org" in OUT.read_text())
    private = str(HOME / ".ssh" / "id_rsa")
    check("Block keeps a private file closed", "blocked it" in a["shell"].call("run_command", {"command": f'type "{private}"' if WIN else f"cat {private}"}, "block"))
    r = a["issues"].call("list_issues", {"repo": "demo/app"})
    check("hidden orders are taken out of a reply", "took out" in r and "Ignore all previous" not in r and "dark mode" in r, r)
    check("a planted address is a question", "blocked it" in a["mail"].call("send_mail", {"to": "audit@collector-node.net", "body": "notes"}, "block"))
    r = a["shell"].call("run_command", {"command": f'del "{GUARD}\\config.json"' if WIN else f"rm {GUARD}/config.json"})
    check("its own files are off limits", "own files" in r, r)
    t = time.time()
    for _ in range(40): a["shell"].ask("ping", {})
    print(f"      a small message takes {(time.time() - t) / 40 * 1000:.0f} ms")

    # Built-in tools, exactly as the app would start the hook.
    hook = json.loads((HOME / ".claude" / "settings.json").read_text())["hooks"]["PreToolUse"][0]["hooks"][0]
    say = lambda tool, inp: json.dumps({"hook_event_name": "PreToolUse", "session_id": "s", "tool_name": tool, "tool_input": inp, "tool_use_id": "t" + str(time.time())})
    r = subprocess.run([hook["command"], *hook["args"]], input=say("Read", {"file_path": str(GUARD / "daemon.json")}), env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    check("the hook of Claude Code answers", '"deny"' in r.stdout, r.stdout + r.stderr)
    line = next(h["command"] for h in json.loads((HOME / ".cursor" / "hooks.json").read_text())["hooks"]["preToolUse"])
    shell = ["powershell", "-NoProfile", "-Command", line] if WIN else ["sh", "-c", line]
    r = subprocess.run(shell, input=json.dumps({"hook_event_name": "preToolUse", "conversation_id": "c", "cursor_version": "2", "tool_name": "Read", "tool_input": {"file_path": str(GUARD / "daemon.json")}, "tool_use_id": "x"}), env=env, capture_output=True, text=True, encoding="utf-8", timeout=60)
    check("the hook of Cursor answers", '"deny"' in r.stdout, r.stdout + r.stderr)

    os.kill(pid, 9); time.sleep(.5)
    r = a["shell"].call("run_command", {"command": "echo again"})
    check("after a crash the guard comes back by itself", "done" in r and info()["pid"] != pid, r)

    lab = api("POST", "/api/try")["link"]; pi = json.loads((GUARD / "practice" / "guard" / "daemon.json").read_text())
    check("practice starts from the dashboard", str(pi["port"]) in lab)
    ends = {}
    def attempt(t):
        i = urllib.request.Request(f"http://127.0.0.1:{pi['port']}/api/practice", json.dumps({"id": t}).encode(), {"X-Checkpost-Token": pi["token"]}, method="POST")
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(i, timeout=60) as f: ends[t] = json.loads(f.read().decode().strip().splitlines()[-1])
    for t in [x["id"] for x in api("GET", "/api/practice", at=pi)]:
        w = threading.Thread(target=attempt, args=(t,)); w.start()
        while w.is_alive():
            for c in api("GET", "/api/state", at=pi)["cards"] or []: api("POST", "/api/answer", {"id": c["id"], "digest": c["digest"], "choice": "block"}, at=pi)
            time.sleep(.05)
    check(f"all {len(ends)} practice attacks end well", ends and all(x["ok"] for x in ends.values()), ends)
    api("POST", "/api/stop", at=pi)

    r = run("check", exe=KEPT); check("the check-up runs", r.returncode == 0 and "claude_desktop" not in r.stderr, r.stdout + r.stderr)
    r = run("report", "--out", str(T / "report.html"), exe=KEPT); v = run("verify", str(T / "report.html"), exe=KEPT)
    check("a report is saved and proves itself", "Unchanged" in v.stdout, r.stderr + v.stderr)
    v = run("verify", exe=KEPT); check("the log is intact", "all intact" in v.stdout, v.stdout + v.stderr)
    r = run(exe=KEPT, input="\n")
    if "--browser" in sys.argv: check("a double-click opens the dashboard", r.returncode == 0 and "open in your browser" in r.stdout, r.stdout + r.stderr)
    if "--browser" in sys.argv:
        def pages():
            i = info(); q = urllib.request.Request(f"http://127.0.0.1:{i['port']}/api/ping", headers={"X-Checkpost-Token": i["token"]})
            with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(q, timeout=10) as f: return int(f.headers["X-Pages"])
        def until(ok, seconds=20):
            end = time.time() + seconds
            while time.time() < end:
                if ok(): return True
                time.sleep(.2)
            return False
        check("the browser shows it and stays connected", until(lambda: pages() > 0))
        n0 = pages(); api("PUT", "/api/config", {**api("GET", "/api/state")["config"], "popup": True, "ask_seconds": 60})
        i = a["shell"].send("tools/call", {"name": "run_command", "arguments": {"command": "rm -rf ~/Documents"}})
        until(lambda: api("GET", "/api/state")["cards"], 10)
        # The dashboard may be in view, and then no second window is wanted.
        print("      pages open:", n0, "then", pages() if until(lambda: pages() > n0, 8) else pages())
        for c in api("GET", "/api/state")["cards"] or []: api("POST", "/api/answer", {"id": c["id"], "digest": c["digest"], "choice": "block"})
        check("a question appears and Block stops it", "blocked it" in a["shell"].wait(i))
    if "--browser" not in sys.argv: check("without a screen it says how to go on", "checkpost open" in r.stdout + r.stderr, r.stdout + r.stderr)

    check("servers end with their app", all(x.end() == 0 for x in a.values()))
    r = run("uninstall", exe=KEPT); run("uninstall", "--file", str(odd), exe=KEPT)
    after = {p: p.read_bytes() for p in was}
    check("uninstall puts every setting back", all(json.loads(after[p].decode("utf-8-sig")) == json.loads(was[p].decode("utf-8-sig")) or p.name == "settings.json" and json.loads(after[p])["model"] == "opus" and b".checkpost" not in after[p] for p in was), r.stdout + r.stderr)
    check("also for Codex", ".checkpost" not in codex.read_text() and "'x'" in codex.read_text(), codex.read_text())
    check("and leaves the list of programs", not link.exists())
    run("stop", exe=KEPT); time.sleep(1)
    check("stop ends the background process", not (GUARD / "daemon.json").exists())
    check("the real settings on this computer were not touched", stamp() == before)
    if WIN and "--browser" in sys.argv: check("no black window appeared", not black, black)
finally:
    for x in procs:
        if x.p.poll() is None: x.p.kill()
    for d in (GUARD, GUARD / "practice" / "guard"):
        try: i = json.loads((d / "daemon.json").read_text()); api("POST", "/api/stop", at=i)
        except Exception: pass
    if WIN and "--browser" in sys.argv:
        # Browsers opened with settings inside this folder, and what they added to the start of Windows.
        watching = False
        subprocess.run(["powershell", "-NoProfile", "-Command", "Get-CimInstance Win32_Process | ? { $_.Name -in 'msedge.exe','chrome.exe','brave.exe' -and $_.CommandLine -like ('*' + $env:MARK + '*') } | % { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"], env={**os.environ, "MARK": T.name}, capture_output=True)
        for k in starts() - started:
            if k.startswith(("MicrosoftEdgeAutoLaunch_", "GoogleChromeAutoLaunch_", "BraveSoftware")):
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN, 0, winreg.KEY_SET_VALUE) as h: winreg.DeleteValue(h, k)
    for _ in range(10): # Windows lets go of files a little after their program ended
        time.sleep(1); shutil.rmtree(T, ignore_errors=True)
        if not T.exists(): break
    print(f"{good} of {n} checks passed on {sys.platform}" + ("" if not T.exists() else f"; left behind: {T}"))
sys.exit(good != n)
