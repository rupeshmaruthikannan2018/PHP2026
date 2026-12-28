"""A made-up package registry that the real npx loads from."""
import base64, datetime, hashlib, http.server, io, json, pathlib, tarfile, threading

SERVER = (pathlib.Path(__file__).parent / "server.js").read_text()

def ago(days): return (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S.000Z")

class Registry:
    """packages: name -> version -> dict(days, deps, js). bad: "name@version" -> advisory."""
    def __init__(self, packages, bad=None, gone=()):
        self.packages, self.bad, self.gone, self.tars = packages, bad or {}, set(gone), {}
        me = self
        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_): pass
            def send(self, code, data, kind="application/json"):
                self.send_response(code); self.send_header("Content-Type", kind); self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
            def do_GET(self):
                p = self.path.strip("/").replace("%2f", "/")
                if p.endswith(".tgz"): return self.send(200, me.tar(*p[:-4].rsplit("/-/", 1)), "application/octet-stream")
                if p not in me.packages: return self.send(404, b"{}")
                if p in me.gone: return self.send(200, json.dumps({"name": p, "time": {"unpublished": {"time": ago(1)}}}).encode())
                vs = me.packages[p]; newest = min(vs, key=lambda v: vs[v]["days"])
                self.send(200, json.dumps({"name": p, "dist-tags": {"latest": newest}, "time": {"created": ago(max(v["days"] for v in vs.values())), **{v: ago(d["days"]) for v, d in vs.items()}},
                    "versions": {v: {**me.manifest(p, v), "dist": {"tarball": f"{me.url}/{p}/-/{v}.tgz", "integrity": "sha512-" + base64.b64encode(hashlib.sha512(me.tar(p, v)).digest()).decode()}} for v in vs}}).encode())
            def do_POST(self):
                b = self.rfile.read(int(self.headers["Content-Length"]))
                if self.headers.get("Content-Encoding") == "gzip": import gzip; b = gzip.decompress(b)
                ask = json.loads(b) if self.path.endswith("/bulk") else {}
                self.send(200, json.dumps({n: [me.bad[f"{n}@{v}"] for v in vs if f"{n}@{v}" in me.bad] for n, vs in ask.items() if any(f"{n}@{v}" in me.bad for v in vs)}).encode())
        self.s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); self.url = f"http://127.0.0.1:{self.s.server_port}"
        threading.Thread(target=self.s.serve_forever, daemon=True).start()
    def manifest(self, p, v):
        d = self.packages[p][v]
        return {"name": p, "version": v, "dependencies": d.get("deps", {}), "main": "index.js", **({} if d.get("lib") else {"bin": {p.split("/")[-1]: "index.js"}})}
    def tar(self, p, v):
        if (p, v) not in self.tars:
            d = self.packages[p][v]; out = io.BytesIO()
            needs = "".join(f"require({json.dumps(n)});\n" for n in d.get("deps", {}))
            js = "#!/usr/bin/env node\n" + needs + d.get("js", "") + ("" if d.get("lib") else f"process.env.LABEL_OF = {json.dumps(p + ' ' + v)};\n" + SERVER)
            with tarfile.open(fileobj=out, mode="w:gz") as t:
                for n, s in (("package/package.json", json.dumps(self.manifest(p, v))), ("package/index.js", js)):
                    i = tarfile.TarInfo(n); i.size = len(s.encode()); i.mode = 0o755; t.addfile(i, io.BytesIO(s.encode()))
            self.tars[p, v] = out.getvalue()
        return self.tars[p, v]
MALWARE = lambda n: {"title": f"Malware in {n}", "severity": "critical", "cwe": ["CWE-506"], "vulnerable_versions": "*"}
