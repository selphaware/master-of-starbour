"""Play the web version on your own computer with no AWS: python web/dev_server.py [port]

Serves web/site and answers /api/* with the same App the Lambda runs, on in-memory storage.
Sign-in is faked: any email and password signs in (the page is told devAuth = true), and
OWNER_EMAILS (comma-separated) get unlimited time.  Listens on 127.0.0.1 only.
"""
from __future__ import annotations

import json
import os
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE / "api"), str(HERE.parent)]

from starbour_web import handler as H  # noqa: E402

SITE = HERE / "site"
DEV_CONFIG = b"window.STARBOUR_CONFIG = { devAuth: true, region: 'local', clientId: 'dev', authDomain: 'localhost', redirectUri: '/' };\n"


class Dev(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(SITE), **kw)

    def log_message(self, fmt, *args):
        sys.stderr.write("dev: " + (fmt % args) + "\n")

    def _api(self, method: str) -> None:
        length = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(length).decode("utf-8") if length else ""
        token = (self.headers.get("authorization") or "").removeprefix("Bearer ").strip()
        claims = {"email": token[4:], "email_verified": "true"} if token.startswith("dev:") else {}
        event = {"rawPath": self.path.split("?")[0], "body": body, "headers": {"accept-encoding": ""},
                 "requestContext": {"http": {"method": method}, "authorizer": {"jwt": {"claims": claims}}}}
        if not claims:
            res = {"statusCode": 401, "headers": {"content-type": "application/json"}, "body": json.dumps({"message": "Unauthorized"})}
        else:
            res = H.handler(event)
        raw = res["body"].encode("utf-8")
        self.send_response(res["statusCode"])
        for k, v in res["headers"].items():
            self.send_header(k, v)
        self.send_header("content-length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith("/api/"):
            return self._api("GET")
        if self.path.split("?")[0] == "/config.js":
            self.send_response(200)
            self.send_header("content-type", "text/javascript")
            self.send_header("content-length", str(len(DEV_CONFIG)))
            self.end_headers()
            self.wfile.write(DEV_CONFIG)
            return
        return super().do_GET()

    def do_POST(self):
        if self.path.startswith("/api/"):
            return self._api("POST")
        self.send_error(405)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    print(f"Master of Starbour (local, no AWS): http://127.0.0.1:{port}/  - any email and password sign in")
    ThreadingHTTPServer(("127.0.0.1", port), Dev).serve_forever()
