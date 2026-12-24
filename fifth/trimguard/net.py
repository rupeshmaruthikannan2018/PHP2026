"""Web requests that carry a key. A redirect to another address is refused, or the key would go there too."""
from __future__ import annotations

import urllib.request
from urllib.parse import urlsplit


class _SameHost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl)[:2] != urlsplit(req.full_url)[:2]:
            return None  # urllib then raises the redirect as an HTTPError
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def urlopen(request, timeout: float):
    return urllib.request.build_opener(_SameHost).open(request, timeout=timeout)
