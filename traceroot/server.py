"""Webhook-only HTTP endpoint. Private report APIs need separate user auth."""

from __future__ import annotations

import json
import hmac
import re
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .core import ConflictError, InputError, get_report, markdown_report
from .webhook import MAX_WEBHOOK_BYTES, accept_webhook


def create_webhook_server(db_path: str | Path, secret: str, host: str = "127.0.0.1",
                          port: int = 8080, operator_token: str = "",
                          allowed_repository_ids: frozenset[int] = frozenset()) -> ThreadingHTTPServer:
    if not secret:
        raise InputError("Webhook secret is required")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            match = re.fullmatch(
                r"/api/v1/repositories/(\d+)/runs/(\d+)/attempts/(\d+)/report(?:\?format=(json|markdown))?",
                self.path)
            if not match:
                self._respond(404, {"code": "NOT_FOUND"})
                return
            repository_id, run_id, attempt = (int(match.group(i)) for i in (1, 2, 3))
            supplied = self.headers.get("Authorization", "")
            if not operator_token or not hmac.compare_digest(supplied, "Bearer " + operator_token):
                self._respond(401, {"code": "UNAUTHENTICATED"})
                return
            if repository_id not in allowed_repository_ids:
                self._respond(404, {"code": "NOT_FOUND"})
                return
            try:
                report = get_report(db_path, repository_id, run_id, attempt)
            except InputError:
                self._respond(404, {"code": "NOT_FOUND"})
                return
            if match.group(4) == "markdown":
                encoded = markdown_report(report).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/markdown; charset=utf-8")
                self.send_header("Content-Length", str(len(encoded)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(encoded)
                return
            self._respond(200, report)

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
    configured = os.environ.get("TRACEROOT_ALLOWED_REPOSITORY_IDS", "")
    try:
        allowed = frozenset(int(part.strip()) for part in configured.split(",") if part.strip())
    except ValueError as exc:
        raise InputError("Invalid TRACEROOT_ALLOWED_REPOSITORY_IDS") from exc
    server = create_webhook_server(db_path, secret, host, port,
                                   os.environ.get("TRACEROOT_OPERATOR_TOKEN", ""), allowed)
    try:
        server.serve_forever()
    finally:
        server.server_close()
