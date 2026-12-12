"""Deterministic HTTP boundary for running the real Angie config; no production traffic or credentials."""

# BaseHTTPRequestHandler method names and container interfaces are prescribed by these external APIs.
# ruff: noqa: N815, S104

import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

LOCK = threading.Lock()
STATE: dict[str, list] = {"auth": [], "service": []}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args):  # noqa: A002 # prescribed stdlib override signature
        pass

    def reply(self, status, data=None, headers=None):
        body = json.dumps(data).encode() if data is not None else b""
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def handle_request(self):
        path = urlsplit(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        if path.path == "/test/reset":
            with LOCK:
                STATE["auth"].clear()
                STATE["service"].clear()
            self.reply(204)
            return
        if path.path == "/test/state":
            with LOCK:
                self.reply(200, STATE)
            return
        if path.path == "/internal/token":
            data = {
                "headers": dict(self.headers),
                "method": self.command,
                "body": body.decode(),
                "aud": parse_qs(path.query).get("aud", [None])[0],
            }
            with LOCK:
                STATE["auth"].append(data)
            auth = self.headers.get("Authorization", "")
            cookie = self.headers.get("Cookie", "")
            actor = self.headers.get("X-Innohassle-User-Id") or self.headers.get("X-Telegram-User-Id") or "all"
            if "," in actor or (self.headers.get("X-Innohassle-User-Id") and self.headers.get("X-Telegram-User-Id")):
                self.reply(403)
                return
            if auth == "Bearer invalid":
                self.reply(401)
                return
            if auth == "Bearer forbidden":
                self.reply(403)
                return
            if auth == "Bearer broken":
                self.reply(418)
                return
            if (
                cookie
                and self.headers.get("X-Original-Method") in {"POST", "PUT", "PATCH", "DELETE"}
                and self.headers.get("Origin") != "https://innohassle.ru"
            ):
                self.reply(403)
                return
            if not auth and not cookie:
                self.reply(200)
                return
            digest = hashlib.sha256(f"{auth}|{cookie}|{actor}|{data['aud']}".encode()).hexdigest()
            authorization = "Bearer internal-" + digest
            self.reply(
                200,
                headers={
                    "X-Internal-Authorization": authorization,
                    "X-Internal-Sub": "caller/" + digest,
                    "Cache-Control": "no-store",
                },
            )
            return
        data = {"headers": dict(self.headers), "method": self.command, "path": self.path, "body": body.decode()}
        with LOCK:
            STATE["service"].append(data)
        self.reply(200, data)

    do_GET = handle_request
    do_POST = handle_request
    do_PUT = handle_request
    do_PATCH = handle_request
    do_DELETE = handle_request
    do_OPTIONS = handle_request


if __name__ == "__main__":
    threading.Thread(target=ThreadingHTTPServer(("0.0.0.0", 8027), Handler).serve_forever, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
