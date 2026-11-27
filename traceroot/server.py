"""Webhook-only HTTP endpoint. Private report APIs need separate user auth."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .core import ConflictError, InputError
from .webhook import MAX_WEBHOOK_BYTES, accept_webhook


def create_webhook_server(db_path: str | Path, secret: str, host: str = "127.0.0.1",
                          port: int = 8080) -> ThreadingHTTPServer:
    if not secret:
        raise InputError("Webhook secret is required")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            if self.path != "/api/v1/webhooks/github":
                self._respond(404, {"code": "NOT_FOUND"})
                return
            length = self.headers.get("Content-Length", "")
            if not length.isdecimal() or int(length) > MAX_WEBHOOK_BYTES:
                self._respond(413, {"code": "PAYLOAD_TOO_LARGE"})
                return
            self.connection.settimeout(10)
            body = self.rfile.read(int(length))
            try:
                result = accept_webhook(
                    db_path, body, self.headers.get("X-Hub-Signature-256", ""),
                    self.headers.get("X-GitHub-Delivery", ""),
                    self.headers.get("X-GitHub-Event", ""), secret)
            except InputError:
                self._respond(401, {"code": "INVALID_WEBHOOK"})
                return
            except ConflictError:
                self._respond(409, {"code": "DELIVERY_CONFLICT"})
                return
            self._respond(202, result)

        def _respond(self, status: int, data: dict) -> None:
            encoded = json.dumps(data, sort_keys=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, fmt: str, *args: object) -> None:
            # No request details or untrusted values enter application logs.
            return

    return ThreadingHTTPServer((host, port), Handler)


def serve_webhooks(db_path: str | Path, secret: str, host: str = "127.0.0.1",
                   port: int = 8080) -> None:
    server = create_webhook_server(db_path, secret, host, port)
    try:
        server.serve_forever()
    finally:
        server.server_close()
