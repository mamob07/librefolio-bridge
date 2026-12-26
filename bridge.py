#!/usr/bin/env python3
"""Read-only bridge between Muse and a self-hosted LibreFolio instance.

Muse authenticates to this bridge with an X-API-Key header. The bridge
keeps the LibreFolio username/password on the owner's server, logs in to
LibreFolio, caches the session cookie and renews it when it expires.

Only allowlisted read endpoints are proxied. Credentials and cookies are
never logged and never returned to the caller.
"""

import hmac
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 1_000_000
MAX_RESPONSE = 20_000_000
UPSTREAM_TIMEOUT = 30

# GET endpoints this bridge will proxy. Everything else is refused,
# including auth, users, settings, backup, panel and uploads.
ALLOWED_GET_PREFIXES = (
    "/api/v1/portfolio",
    "/api/v1/brokers",
    "/api/v1/transactions",
    "/api/v1/assets",
    "/api/v1/fx",
    "/api/v1/utilities",
    "/api/v1/ai-export/catalog",
    "/api/v1/auth/me",
    "/api/v1/system/info",
    "/api/v1/system/health",
    "/api/v1/system/ready",
)
# POST endpoints that only read/compute. AI Export snapshot is read-only.
ALLOWED_POST_PATHS = (
    "/api/v1/ai-export/snapshot",
)
# Never proxy import/upload subtrees, even under an allowed prefix.
BLOCKED_SEGMENTS = ("/import", "/upload")


def read_secret(name: str) -> str:
    """Read a secret from NAME_FILE if set, otherwise from NAME."""
    file_path = os.environ.get(f"{name}_FILE", "").strip()
    if file_path:
        with open(file_path, encoding="utf-8") as fh:
            return fh.read().strip()
    return os.environ.get(name, "").strip()


BASE_URL = os.environ.get("LIBREFOLIO_BASE_URL", "").rstrip("/")
USERNAME = read_secret("LIBREFOLIO_USERNAME")
PASSWORD = read_secret("LIBREFOLIO_PASSWORD")
BRIDGE_API_KEY = read_secret("BRIDGE_API_KEY")
PORT = int(os.environ.get("PORT", "8080"))


def check_config() -> None:
    problems = []
    if not BASE_URL.startswith(("http://", "https://")):
        problems.append("LIBREFOLIO_BASE_URL must start with http:// or https://")
    if not USERNAME:
        problems.append("LIBREFOLIO_USERNAME is empty")
    if not PASSWORD:
        problems.append("LIBREFOLIO_PASSWORD is empty")
    if len(BRIDGE_API_KEY) < 32:
        problems.append("BRIDGE_API_KEY must be at least 32 characters")
    if problems:
        for problem in problems:
            print(f"config error: {problem}", file=sys.stderr)
        raise SystemExit(2)


class LibreFolioSession:
    """Caches the LibreFolio session cookie and renews it on demand."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cookie = ""
        self._expires_at = 0.0

    def _login_locked(self) -> None:
        payload = json.dumps({"username": USERNAME, "password": PASSWORD}).encode()
        request = urllib.request.Request(
            BASE_URL + "/api/v1/auth/login",
            data=payload,
            method="POST",
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT) as response:
            response.read(MAX_RESPONSE)
            set_cookie = response.headers.get("Set-Cookie", "")
        cookie_pair = set_cookie.split(";", 1)[0].strip()
        if not cookie_pair.startswith("session="):
            raise RuntimeError("LibreFolio login did not return a session cookie")
        max_age = 3600
        for part in set_cookie.split(";")[1:]:
            part = part.strip()
            if part.lower().startswith("max-age="):
                try:
                    max_age = int(part.split("=", 1)[1])
                except ValueError:
                    pass
        self._cookie = cookie_pair
        # Renew a minute early, but never sooner than 30 seconds from now.
        self._expires_at = time.time() + max(30, max_age - 60)

    def cookie(self, force_refresh: bool = False) -> str:
        with self._lock:
            if force_refresh or not self._cookie or time.time() >= self._expires_at:
                self._login_locked()
            return self._cookie


SESSION = LibreFolioSession()


def upstream(method: str, path_with_query: str, body: bytes, content_type: str):
    """Call LibreFolio, re-logging in once if the session was rejected."""
    last_error = None
    for attempt in (0, 1):
        headers = {
            "Accept": "application/json",
            "Cookie": SESSION.cookie(force_refresh=attempt == 1),
        }
        if body:
            headers["Content-Type"] = content_type or "application/json"
        request = urllib.request.Request(
            BASE_URL + path_with_query, data=body or None, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=UPSTREAM_TIMEOUT) as response:
                return response.status, response.headers.get("Content-Type", "application/json"), response.read(MAX_RESPONSE)
        except urllib.error.HTTPError as exc:
            data = exc.read(MAX_RESPONSE)
            if exc.code == 401 and attempt == 0:
                last_error = exc
                continue
            return exc.code, exc.headers.get("Content-Type", "application/json"), data
    raise RuntimeError(f"LibreFolio kept rejecting the session: {last_error}")


def is_allowed(method: str, path: str) -> bool:
    if ".." in path or "\\" in path:
        return False
    if any(segment in path for segment in BLOCKED_SEGMENTS):
        return False
    if method == "GET":
        return any(path == prefix or path.startswith(prefix + "/") for prefix in ALLOWED_GET_PREFIXES)
    if method == "POST":
        return path in ALLOWED_POST_PATHS
    return False


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "librefolio-bridge/1.0"

    def log_message(self, fmt, *args):  # keep logs free of query strings
        sys.stderr.write("%s %s\n" % (self.command, urllib.parse.urlsplit(self.path).path))

    def _send(self, status: int, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload).encode())

    def _handle(self, method: str) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)

        if path == "/healthz" and method == "GET":
            self._send_json(200, {"status": "ok"})
            return

        provided = self.headers.get("X-API-Key", "")
        if not hmac.compare_digest(provided, BRIDGE_API_KEY):
            self._send_json(401, {"error": "unauthorized"})
            return

        if not is_allowed(method, path):
            self._send_json(403, {"error": "endpoint_not_allowed", "method": method, "path": path})
            return

        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            self._send_json(413, {"error": "body_too_large"})
            return
        body = self.rfile.read(length) if length else b""

        path_with_query = path + (("?" + parsed.query) if parsed.query else "")
        try:
            status, content_type, data = upstream(
                method, path_with_query, body, self.headers.get("Content-Type", "")
            )
        except Exception as exc:  # login or network failure, no secrets in message
            print(f"upstream error: {type(exc).__name__}: {exc}", file=sys.stderr)
            self._send_json(502, {"error": "upstream_unavailable"})
            return
        self._send(status, data, content_type)

    def do_GET(self):
        self._handle("GET")

    def do_POST(self):
        self._handle("POST")

    def do_PUT(self):
        self._handle("PUT")

    def do_PATCH(self):
        self._handle("PATCH")

    def do_DELETE(self):
        self._handle("DELETE")


def main() -> None:
    check_config()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"librefolio-bridge listening on :{PORT}, upstream {BASE_URL}", file=sys.stderr)
    server.serve_forever()


if __name__ == "__main__":
    main()
