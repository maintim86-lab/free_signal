"""A tiny HTTP API that lets the website talk to the bot. Standard library only.

`routes` maps (method, path) to a function(params, client_ip) -> (http_status, json_payload).
GET params come from the query string, POST params from the JSON body. GET /health is built in.
"""
from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

logger = logging.getLogger(__name__)


def start(port: int, routes: dict, origins=("*",)) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        server_version = "AgentAPI"

        def log_message(self, *args):
            pass

        def _allowed_origin(self) -> str | None:
            """The Origin to echo back, "" when the request has none, None when it is not allowed."""
            origin = self.headers.get("Origin", "")
            if "*" in origins:
                return "*"
            if not origin or origin in origins:
                return origin
            return None

        def _send(self, code: int, payload: dict | None = None) -> None:
            body = b"" if payload is None else json.dumps(payload).encode()
            self.send_response(code)
            if body:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            origin = self._allowed_origin()
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "POST, GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
            self.end_headers()
            if body and self.command != "HEAD":
                self.wfile.write(body)

        def _client_ip(self) -> str:
            # Behind Railway's proxy every visitor shares one socket address; use the one the proxy appended.
            forwarded = self.headers.get("X-Forwarded-For", "")
            return forwarded.split(",")[-1].strip() or self.client_address[0]

        def _dispatch(self, method: str, path: str, params: dict) -> None:
            handler = routes.get((method, path))
            if handler is None:
                return self._send(404, {"error": "Not found"})
            try:
                status, payload = handler(params, self._client_ip())
            except Exception:
                logger.exception("%s %s failed", method, path)
                status, payload = 500, {"error": "Something went wrong. Please try again."}
            self._send(status, payload)

        def do_OPTIONS(self):
            self._send(403 if self._allowed_origin() is None else 204)

        def do_HEAD(self):
            self._send(200, {"ok": True})

        def do_GET(self):
            parts = urlsplit(self.path)
            if parts.path == "/health":
                return self._send(200, {"ok": True})
            if self._allowed_origin() is None:
                return self._send(403, {"error": "This site is not allowed to use the agent."})
            params = {key: values[0] for key, values in parse_qs(parts.query).items()}
            params["_auth"] = self.headers.get("Authorization", "")  # set here, never taken from the client
            self._dispatch("GET", parts.path, params)

        def do_POST(self):
            path = urlsplit(self.path).path
            if self._allowed_origin() is None:
                return self._send(403, {"error": "This site is not allowed to use the agent."})
            if "application/json" not in self.headers.get("Content-Type", ""):
                return self._send(400, {"error": "Send JSON."})
            try:
                length = int(self.headers.get("Content-Length", 0))
                data = json.loads(self.rfile.read(length) or b"{}") if 0 < length <= 2000 else None
            except ValueError:
                data = None
            if not isinstance(data, dict):
                return self._send(400, {"error": "Send a JSON object."})
            data["_auth"] = self.headers.get("Authorization", "")
            self._dispatch("POST", path, data)

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, name="agent-api", daemon=True).start()
    logger.info("Agent API listening on port %s", port)
    return server
