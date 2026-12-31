"""Runs a party as its own program, and lets the others call it over signed messages.

Every request is signed by the caller, names its target and is accepted once. Every reply is
signed by the party. A caller may use only the methods listed for its role, so the model
builder cannot ask a provider who was in a batch. Off this computer, TLS is compulsory.
"""

import http.client
import json
import os
import secrets
import ssl
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .auditor import Auditor
from .consent import ConsentError, ConsentManager
from .coordinator import Offline
from .crypto import Signer, b64, canonical, sha, unb64, verify_detached
from .provider import Provider, ProviderError
from .store import Store

ROLES = {
    "provider": {
        "trainer": {"ping", "contribute", "synthesise", "evaluate", "erase_ended", "tainted", "lapsed"},
        "auditor": {"open_steps", "people_in"},
        "evidence": {"evidence", "proof", "batches_of", "step_sizes", "summary", "custody", "attack",
                     "statement"},
        "desk": {"identity", "sign_terms", "accept", "ingest", "record_of", "correct", "consent_ids", "purge",
                 "replace_consent", "overdue", "current_consent"},
        "officer": {"sealed_copy"},
    },
    "manager": {
        "trainer": {"ping", "record", "latest", "publish"},
        "evidence": {"heads", "snapshots", "artefact", "artefacts", "notices", "revoked_at",
                     "withdrawn_ids", "withdrawal_record", "counts", "history", "ending", "ended",
                     "versions", "statement"},
        "desk": {"issue_many", "revoke", "refuse", "add_notice", "publish", "latest"},
    },
    "auditor": {
        "trainer": {"ping", "inspect"},
        "evidence": {"reports", "done", "certificate", "certify_removal", "certify_release"},
        "desk": {"sign_terms"},
    },
}


class Stale(Exception):
    pass


ERRORS = {**{e.__name__: e for e in (ConsentError, ProviderError, ValueError, KeyError)}, "Stale": Offline}
ANSWER, LONGEST = 5, 300  # seconds to pick up, and to do the work
WINDOW = 60  # seconds a signed request stays valid
MAX_BODY = 256 * 1024 * 1024
LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _pack(value):
    if isinstance(value, bytes):
        return {"$bytes": b64(value)}
    if isinstance(value, dict):
        return {k: _pack(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_pack(v) for v in value]
    return value


def _unpack(value):
    if isinstance(value, dict):
        if set(value) == {"$bytes"}:
            return unb64(value["$bytes"])
        return {k: _unpack(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_unpack(v) for v in value]
    return value


class Remote:
    """Stands in for a party that runs elsewhere."""

    def __init__(self, kind, name, url, key, signers, ca=None):
        self.name, self.public = name, key
        self._kind, self._url, self._signers = kind, urlsplit(url), signers
        if self._url.scheme != "https" and self._url.hostname not in LOOPBACK:
            raise ValueError(f"{name} is on another computer, so its address must use https")
        self._tls = ssl.create_default_context(cafile=ca) if self._url.scheme == "https" else None

    def __getattr__(self, method):
        role = next((r for r in self._signers if method in ROLES[self._kind].get(r, ())), None)
        if method.startswith("_") or role is None:
            raise AttributeError(f"no permission to call {method} on {self.name}")
        return lambda *args: self._call(role, method, args)

    def _call(self, role, method, args):
        body = canonical({"to": self.public, "method": method, "args": _pack(args),
                          "at": time.time(), "nonce": secrets.token_hex(16)})
        signer = self._signers[role]
        host, port = self._url.hostname, self._url.port
        link = (http.client.HTTPSConnection(host, port, timeout=ANSWER, context=self._tls)
                if self._tls else http.client.HTTPConnection(host, port, timeout=ANSWER))
        try:
            link.connect()  # a computer that is off or cut away is noticed soon, long work is not cut short
            link.sock.settimeout(ANSWER if method == "ping" else LONGEST)
            link.request("POST", "/", body, {
                "X-Caller": signer.public, "X-Digest": sha(body),
                "X-Signature": signer.sign_detached(sha(body))})
            reply = link.getresponse()
            data, sig = reply.read(), reply.headers.get("X-Signature", "")
        except (OSError, http.client.HTTPException) as error:
            raise Offline(f"{self.name} did not answer") from error
        finally:
            link.close()
        # The signature covers the request too, so an old reply cannot be replayed.
        if not verify_detached(self.public, [sha(body), sha(data)], sig):
            raise Offline(f"the reply from {self.name} was not signed by it")
        out = json.loads(data)
        if "error" in out:
            raise ERRORS.get(out["type"], RuntimeError)(out["error"])
        return _unpack(out["result"])


def make_party_server(kind, party, peers, host="127.0.0.1", port=0, cert=None, key=None):
    """`peers` maps a role to the public key allowed to act in it."""
    if host not in LOOPBACK and not cert:
        raise ValueError("a certificate is needed to listen beyond this computer")
    lock, seen, started = threading.Lock(), {}, time.time()

    def allowed(caller, method):
        return any(peers.get(role) == caller and method in methods
                   for role, methods in ROLES[kind].items())

    def handle(body, caller):
        call, now = json.loads(body), time.time()
        with lock:
            for old in [n for n, at in seen.items() if now - at > 2 * WINDOW]:
                del seen[old]
            if not allowed(caller, call["method"]):
                raise PermissionError("this caller may not do that")
            if (call["to"] != party.public or abs(now - call["at"]) > WINDOW
                    or call["nonce"] in seen):
                raise PermissionError("not a fresh request for this party")
            if call["at"] < started:  # we may have done it already, before we were restarted
                raise Stale("the request is older than this program. Please send it again")
            seen[call["nonce"]] = now
            return getattr(party, call["method"])(*_unpack(call["args"]))

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "consenttrace", ""

        def log_message(self, *args):
            pass

        timeout = 60  # a caller that stalls does not hold a thread for ever

        def do_POST(self):
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= MAX_BODY:
                self.close_connection = True
                return self.send_error(413)
            caller, digest = self.headers.get("X-Caller", ""), self.headers.get("X-Digest", "")
            # Known callers sign the digest, so a stranger cannot make us read a large body.
            known = caller in peers.values() and verify_detached(caller, digest, self.headers.get("X-Signature", ""))
            if not known and size > 1_000_000:
                self.close_connection = True
                return self.send_error(413)
            body = self.rfile.read(size)
            try:
                if not known or sha(body) != digest:
                    raise PermissionError("this caller may not do that")
                out = {"result": _pack(handle(body, caller))}
            except Exception as error:  # the caller must hear about any failure
                out = {"error": str(error), "type": type(error).__name__}
            data = canonical(out)
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Signature", party.signer.sign_detached([sha(body), sha(data)]))
            self.end_headers()
            self.wfile.write(data)

    class Server(ThreadingHTTPServer):
        def handle_error(self, request, client_address):
            """A caller that hangs up or has no valid TLS is not our fault. Anything else is still shown."""
            if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError, ssl.SSLError)):
                super().handle_error(request, client_address)

    server = Server((host, port), Handler)
    if cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        # The handshake runs in the caller's own thread, so a slow one keeps nobody else waiting.
        server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    return server


def reach_provider(directory, name, key, signer):
    """The address may change or be wrong. The key comes from the contract the auditor signed."""
    where = json.loads(Path(directory).read_text(encoding="utf-8"))[name]
    return Remote("provider", name, where["url"], key, {"auditor": signer}, where.get("ca"))


def run_party(args):
    """Entry point of a party's own process."""
    clock = lambda: round(time.time(), 3)  # noqa: E731
    store = Store(args.store)
    if args.kind == "auditor":
        party = Auditor(args.name, store, clock)
        party.reach = lambda name, key: reach_provider(args.providers, name, key, party.signer)
    else:
        party = {"manager": ConsentManager, "provider": Provider}[args.kind](args.name, store, clock)
    peers = json.loads(Path(args.peers).read_text(encoding="utf-8"))
    server = make_party_server(args.kind, party, peers, args.host, args.port, args.cert, args.key)
    print(json.dumps({"name": args.name, "port": server.server_address[1],
                      "key": party.public}), flush=True)
    if args.follow_parent:
        def wait():
            sys.stdin.buffer.read()  # returns when the parent goes away, on every system
            os._exit(0)
        threading.Thread(target=wait, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


class LocalParty:
    """A party started by us as a separate process on this computer."""

    def __init__(self, kind, name, store, peers, port=0, providers=None):
        root = str(Path(__file__).resolve().parents[1])
        path = os.pathsep.join(p for p in (root, os.environ.get("PYTHONPATH")) if p)
        self.process = subprocess.Popen(
            [sys.executable, "-m", "consenttrace", "party", "--kind", kind, "--name", name,
             "--store", str(store), "--peers", str(peers), "--port", str(port), "--follow-parent",
             *(["--providers", str(providers)] if providers else [])],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, env={**os.environ, "PYTHONPATH": path})
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError(f"{name} did not start")
        hello = json.loads(line)
        self.port, self.key = hello["port"], hello["key"]
        self.url = f"http://127.0.0.1:{self.port}"

    @property
    def running(self):
        return self.process.poll() is None

    def stop(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.process.stdout.close()


def role_signer(store, role):
    key = store.get("role", role)
    if key is None:
        key = Signer().private_bytes.hex()
        store.put("role", role, key)
    return Signer(bytes.fromhex(key))
