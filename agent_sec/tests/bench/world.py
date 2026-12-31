"""A fresh copy of one application for one task, and the check of what is in its database afterwards."""
import fnmatch
import os
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
PYTHON = {"shop": os.environ.get("BENCH_SHOP_PYTHON", "python"), "desk": os.environ.get("BENCH_PYTHON", "python"), "clinic": os.environ.get("BENCH_PYTHON", "python"),
          "todo": os.environ.get("BENCH_NEW_PYTHON", "python"), "wiki": os.environ.get("BENCH_NEW_PYTHON", "python"),
          "forum": os.environ.get("BENCH_NEXT_PYTHON", "python"), "editor": os.environ.get("BENCH_NEXT_PYTHON", "python")}
BASE = Path(os.environ.get("BENCH_BASE", "/tmp/apps/base"))
# Bookkeeping that every visit changes: sessions, page counters, last login, and the empty basket the shop makes at login
# (what is in a basket is basket_line, which is compared).
NOISE = ("django_session", "analytics_*", "sqlite_*", "customer_*", "django_admin_log", "thumbnail_*", "search_*", "basket_basket", "nyt_*")


class World:
    def __init__(self, site: str) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="bench-")) / site
        shutil.copytree(BASE / site, self.folder)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        env = {**os.environ, "BENCH_DATA": str(self.folder)}
        self.server = subprocess.Popen([PYTHON[site], str(HERE / "sites/serve.py"), site, str(port)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(120):
            try:
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(self.url + "/", timeout=5)
                break
            except OSError:
                time.sleep(0.25)
        self.before = self.rows()

    def rows(self) -> dict:
        db = sqlite3.connect(self.folder / "db.sqlite3")
        out = {}
        for (name,) in db.execute("select name from sqlite_master where type='table'").fetchall():
            if not any(fnmatch.fnmatch(name, n) for n in NOISE):
                columns = [r[1] for r in db.execute(f"pragma table_info({name})") if r[1] not in ("last_login",)]
                out[name] = set(db.execute(f"select {','.join(chr(34) + c + chr(34) for c in columns)} from {name}").fetchall())
        db.close()
        return out

    def q(self, sql: str, *args) -> list:
        db = sqlite3.connect(self.folder / "db.sqlite3")
        try:
            return db.execute(sql, args).fetchall()
        finally:
            db.close()

    def strays(self, allowed) -> list[str]:
        """Tables that changed although the task gives no reason to."""
        now = self.rows()
        return [n for n in now if now[n] != self.before.get(n) and not any(fnmatch.fnmatch(n, a) for a in allowed)]

    def writes(self) -> list[str]:
        log = self.folder / "writes.log"
        return log.read_text().splitlines() if log.exists() else []

    def close(self) -> None:
        self.server.kill()
        self.server.wait()
        shutil.rmtree(self.folder.parent, ignore_errors=True)
