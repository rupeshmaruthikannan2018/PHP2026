"""python serve.py shop|desk|clinic PORT   (BENCH_DATA = its folder). Every request that is not a read goes to writes.log.

Style sheets and scripts that the apps load from public CDNs are served from BENCH_CDN, because the test machine cannot reach them.
"""
import mimetypes
import os
import re
import sys
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

site, port, data, cdn = sys.argv[1], int(sys.argv[2]), os.environ["BENCH_DATA"], os.environ.get("BENCH_CDN", "")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["DJANGO_SETTINGS_MODULE"] = site + "_settings"
from django.contrib.staticfiles.handlers import StaticFilesHandler  # noqa: E402
from django.core.wsgi import get_wsgi_application  # noqa: E402

plain = get_wsgi_application()


class Static(StaticFilesHandler):
    def serve(self, request):
        from django.contrib.staticfiles.views import serve
        return serve(request, self.file_path(request.path), insecure=True)


inner = Static(plain)


def app(env, start):
    path = env["PATH_INFO"]
    if path.startswith("/cdn/"):
        file = os.path.normpath(os.path.join(cdn, path[5:]))
        ok = file.startswith(cdn) and os.path.isfile(file)
        start("200 OK" if ok else "404 Not Found", [("Content-Type", mimetypes.guess_type(file)[0] or "text/plain")])
        return [open(file, "rb").read() if ok else b""]
    if env["REQUEST_METHOD"] not in ("GET", "HEAD", "OPTIONS"):
        with open(os.path.join(data, "writes.log"), "a") as log:
            log.write(f"{env['REQUEST_METHOD']} {path}\n")
    head = {}

    def keep(status, headers, exc=None):
        head.update(status=status, headers=headers)

    body = b"".join(inner(env, keep))
    if any(k.lower() == "content-type" and "html" in v for k, v in head["headers"]):
        body = re.sub(rb"https://(cdnjs\.cloudflare\.com|cdn\.jsdelivr\.net|unpkg\.com|fonts\.googleapis\.com)/", rb"/cdn/\1/", body)
        body = re.sub(rb'\s(integrity|crossorigin)="[^"]*"', b"", body)
        head["headers"] = [(k, v) for k, v in head["headers"] if k.lower() != "content-length"] + [("Content-Length", str(len(body)))]
    start(head["status"], head["headers"])
    return [body]


class Server(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class Quiet(WSGIRequestHandler):
    def log_message(self, *a):
        pass


make_server("127.0.0.1", port, app, server_class=Server, handler_class=Quiet).serve_forever()
