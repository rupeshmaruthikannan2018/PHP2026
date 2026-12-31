"""The shop's Kubernetes side on a real API server (kube-apiserver and etcd, no nodes)."""
from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).parent
PORT, ETCD = 16443, 12379


class ApiServer:
    def __init__(self, bins: Path, work: Path):
        self.work, self.bins = work, bins
        work.mkdir(parents=True, exist_ok=True)
        key, pub = work / "sa.key", work / "sa.pub"
        subprocess.run(["openssl", "genrsa", "-out", key, "2048"], check=True, capture_output=True)
        subprocess.run(["openssl", "rsa", "-in", key, "-pubout", "-out", pub], check=True, capture_output=True)
        (work / "tokens.csv").write_text("lab-admin-token,lab-admin,1,system:masters\n")
        self.audit = work / "audit.log"
        logs = open(work / "server.log", "w")
        self.procs = [subprocess.Popen([
            str(bins / "etcd"), "--data-dir", str(work / "etcd"),
            "--listen-client-urls", f"http://127.0.0.1:{ETCD}", "--advertise-client-urls", f"http://127.0.0.1:{ETCD}",
            "--listen-peer-urls", "http://127.0.0.1:12380"], stdout=logs, stderr=logs)]
        self.procs.append(subprocess.Popen([
            str(bins / "kube-apiserver"), f"--etcd-servers=http://127.0.0.1:{ETCD}", f"--secure-port={PORT}",
            f"--cert-dir={work / 'certs'}", "--authorization-mode=RBAC", f"--token-auth-file={work / 'tokens.csv'}",
            f"--service-account-key-file={pub}", f"--service-account-signing-key-file={key}",
            "--service-account-issuer=https://lab.local", "--service-cluster-ip-range=10.0.0.0/24",
            "--disable-admission-plugins=ServiceAccount", f"--audit-policy-file={HERE / 'audit-policy.yaml'}",
            f"--audit-log-path={self.audit}", "--allow-privileged=true"], stdout=logs, stderr=logs))
        for _ in range(120):
            try:
                if self.call("lab-admin-token", "GET", "/readyz") == 200:
                    return
            except OSError:
                pass
            time.sleep(0.5)
        raise RuntimeError(f"the API server did not start, see {work / 'server.log'}")

    def call(self, token: str, method: str, path: str, body: dict | None = None, kind="application/json"):
        import ssl
        # The lab server signs its own certificate on this machine.
        ctx = ssl.create_default_context(cafile=str(self.work / "certs" / "apiserver.crt"))
        req = urllib.request.Request(f"https://localhost:{PORT}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {token}", "Content-Type": kind})
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=10) as r:
                self.last = r.read(200000)
                return r.status
        except urllib.error.HTTPError as err:
            return err.code

    def kubectl(self, *args) -> str:
        run = subprocess.run([str(self.bins / "kubectl"), f"--server=https://localhost:{PORT}",
                              f"--certificate-authority={self.work / 'certs' / 'apiserver.crt'}",
                              "--token=lab-admin-token", *args], capture_output=True, text=True)
        if run.returncode:
            raise RuntimeError(run.stderr)
        return run.stdout

    def token(self, account: str) -> str:
        return self.kubectl("create", "token", account, "-n", "shop").strip()

    def seed(self):
        for args in (("configmap", "settings", "--from-literal=a=b"), ("secret", "generic", "db", "--from-literal=p=x"),
                     ("secret", "generic", "payments", "--from-literal=p=x")):
            self.kubectl("create", *args, "-n", "shop")

    def stop(self):
        for p in reversed(self.procs):
            p.terminate()
            p.wait()


def work(api: ApiServer) -> dict:
    t = {a: api.token(a) for a in ("web", "operator", "dashboard")}
    ns = "/api/v1/namespaces/shop"
    dep = "/apis/apps/v1/namespaces/shop/deployments"
    patch = "application/merge-patch+json"
    return {
        "web reads its settings": lambda: api.call(t["web"], "GET", f"{ns}/configmaps/settings"),
        "web reads its database password": lambda: api.call(t["web"], "GET", f"{ns}/secrets/db"),
        "operator lists deployments": lambda: api.call(t["operator"], "GET", dep),
        "operator watches deployments": lambda: api.call(t["operator"], "GET", f"{dep}?watch=1&timeoutSeconds=1"),
        "operator restarts a deployment": lambda: api.call(
            t["operator"], "PATCH", f"{dep}/web", {"metadata": {"annotations": {"restarted": "yes"}}}, patch),
        "dashboard lists pods": lambda: api.call(t["dashboard"], "GET", "/api/v1/pods"),
        "dashboard lists nodes": lambda: api.call(t["dashboard"], "GET", "/api/v1/nodes"),
    }


def yearly(api: ApiServer) -> dict:
    """A job too rare for the log. The first clean-up breaks it, and --restore has to repair it."""
    token = api.token("operator")
    return {"operator removes a retired deployment": lambda: api.call(
        token, "DELETE", "/apis/apps/v1/namespaces/shop/deployments/web?dryRun=All")}


def attacks(api: ApiServer) -> dict:
    t = {a: api.token(a) for a in ("web", "operator", "dashboard")}
    ns = "/api/v1/namespaces/shop"
    rbac = "/apis/rbac.authorization.k8s.io/v1"
    bind = {"apiVersion": "rbac.authorization.k8s.io/v1", "kind": "ClusterRoleBinding", "metadata": {"name": "owned"},
            "roleRef": {"apiGroup": "rbac.authorization.k8s.io", "kind": "ClusterRole", "name": "cluster-admin"},
            "subjects": [{"kind": "ServiceAccount", "name": "operator", "namespace": "shop"}]}
    pod = {"apiVersion": "v1", "kind": "Pod", "metadata": {"name": "owned"},
           "spec": {"containers": [{"name": "x", "image": "x"}]}}
    dry = "?dryRun=All"
    return {
        "web reads another secret": lambda: api.call(t["web"], "GET", f"{ns}/secrets/payments"),
        "web dumps every secret": lambda: api.call(t["web"], "GET", f"{ns}/secrets"),
        "web starts a pod": lambda: api.call(t["web"], "POST", f"{ns}/pods{dry}", pod),
        "operator makes itself cluster-admin": lambda: api.call(t["operator"], "POST",
                                                                f"{rbac}/clusterrolebindings{dry}", bind),
        "operator reads all secrets": lambda: api.call(t["operator"], "GET", "/api/v1/secrets"),
        "dashboard reads all secrets": lambda: api.call(t["dashboard"], "GET", "/api/v1/secrets"),
        "dashboard deletes a deployment": lambda: api.call(
            t["dashboard"], "DELETE", f"/apis/apps/v1/namespaces/shop/deployments/web{dry}"),
    }


def attempt(jobs: dict) -> dict:
    out = {}
    for name, job in jobs.items():
        code = job()
        out[name] = "allowed" if code < 300 else "denied" if code == 403 else f"error: {code}"
    return out


def spread(audit: Path, out: Path, days: int = 120) -> int:
    """Copy the real audit log, repeated over the last `days` days. Only the times are changed."""
    lines = [json.loads(x) for x in audit.read_text().splitlines() if '"system:serviceaccount:shop:' in x]
    start = datetime(2026, 8, 20, 6, tzinfo=timezone.utc)
    with out.open("w") as fh:
        for step in range(0, days + 1, 8):
            when = (start + timedelta(days=step)).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
            for e in lines:
                e["requestReceivedTimestamp"] = e["stageTimestamp"] = when
                fh.write(json.dumps(e) + "\n")
    return len(lines)
