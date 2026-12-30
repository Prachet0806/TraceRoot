"""HTTP API server: signed webhooks, OIDC job-evidence, and role-authorized endpoints."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
import urllib.parse
import uuid
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .core import (ConflictError, InputError, _connect, delete_evidence,
                   get_cited_lines, get_report, markdown_report, record_audit_event, redact)
from .evidence import submit_job_evidence
from .pipeline import create_analysis_operation_atomic
from .webhook import MAX_WEBHOOK_BYTES, accept_webhook


ROLE_RANK = {"READER": 1, "MAINTAINER": 2, "TENANT_ADMIN": 3}


def _encode_cursor(created_at: int, item_id: str) -> str:
    raw = json.dumps({"t": created_at, "i": item_id}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _decode_cursor(cursor: str) -> tuple[int, str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        if not isinstance(data, dict) or not isinstance(data.get("t"), int) or not isinstance(data.get("i"), str)\
                or not 0 <= data["t"] < 2**63:
            raise ValueError("Invalid cursor")
        return data["t"], data["i"]
    except (ValueError, UnicodeError, json.JSONDecodeError) as exc:
        raise InputError("Invalid or expired cursor") from exc


def _page_limit(query: dict[str, list[str]]) -> int:
    raw = query.get("limit", ["50"])[0]
    return max(1, min(int(raw), 100)) if re.fullmatch(r"\d{1,18}", raw) else 50


def vacuum_database(db_path: str | Path) -> bool:
    """Rewrite the SQLite file so deleted evidence text does not survive in free pages.

    Returns False when another connection holds a lock; the deletion itself is
    already committed and the next successful vacuum completes the purge.
    """
    try:
        with closing(sqlite3.connect(str(db_path), timeout=10)) as conn:
            conn.execute("VACUUM")
        return True
    except sqlite3.OperationalError:
        return False


def create_user_token(db_path: str | Path, github_user_id: int, raw_token: str,
                      ttl_seconds: int = 86400) -> None:
    if not raw_token or github_user_id <= 0:
        raise InputError("Valid github_user_id and raw_token are required")
    token_hash = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
    expires_at = int(time.time()) + ttl_seconds
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("INSERT OR REPLACE INTO api_token VALUES (?,?,?)",
                     (token_hash, github_user_id, expires_at))


def create_webhook_server(db_path: str | Path, secret: str, host: str = "127.0.0.1",
                          port: int = 8080, operator_token: str = "",
                          allowed_repository_ids: frozenset[int] = frozenset(),
                          oidc_audience: str = "traceroot",
                          oidc_key_resolver: Any = None,
                          oauth_client: Any = None) -> ThreadingHTTPServer:
    if not secret:
        raise InputError("Webhook secret is required")
    with closing(_connect(db_path)):
        pass

    class Handler(BaseHTTPRequestHandler):
        def _authenticate_user(self) -> int | None:
            header = self.headers.get("Authorization", "")
            if not header.startswith("Bearer "):
                return None
            raw = header[7:]
            if not raw:
                return None
            token_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            with closing(_connect(db_path)) as conn:
                row = conn.execute("SELECT github_user_id, expires_at FROM api_token WHERE token_hash=?",
                                   (token_hash,)).fetchone()
                if row is None:
                    return None
                if row["expires_at"] is not None and row["expires_at"] <= int(time.time()):
                    return None
                return int(row["github_user_id"])

        def _authorize_repo(self, user_id: int, github_repo_id: int, min_role: str) -> str | None:
            """Return 'OK', 'NOT_FOUND' (tenant-neutral), or 'FORBIDDEN'."""
            with closing(_connect(db_path)) as conn:
                row = conn.execute("""SELECT u.role FROM user_role u
                    JOIN repository r ON r.id=u.repository_id
                    WHERE u.github_user_id=? AND r.github_repo_id=?
                    AND r.installation_status='ACTIVE'""",
                    (user_id, github_repo_id)).fetchone()
                if row is None:
                    return "NOT_FOUND"
                if ROLE_RANK.get(row["role"], 0) < ROLE_RANK[min_role]:
                    return "FORBIDDEN"
                return "OK"

        def _error(self, status: int, code: str, message: str) -> None:
            self._respond(status, {"code": code, "message": message, "request_id": str(uuid.uuid4())})

        def _read_json_body(self, limit: int = 100_000) -> dict[str, Any]:
            length = self.headers.get("Content-Length", "")
            if not length.isdecimal() or int(length) > limit:
                raise ConflictError("PAYLOAD_TOO_LARGE")
            raw = self.rfile.read(int(length))
            try:
                data = json.loads(raw)
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise InputError("Invalid JSON body") from exc
            if not isinstance(data, dict):
                raise InputError("JSON body must be an object")
            return data

        def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            query = urllib.parse.parse_qs(parsed.query)

            if path == "/healthz":
                self._respond(200, {"status": "ok"})
                return

            # Legacy single-operator pilot report endpoint
            legacy = re.fullmatch(r"/api/v1/repositories/(\d{1,18})/runs/(\d{1,18})/attempts/(\d{1,18})/report", path)
            if legacy:
                repository_id, run_id, attempt = (int(legacy.group(i)) for i in (1, 2, 3))
                supplied = self.headers.get("Authorization", "")
                if not operator_token or not hmac.compare_digest(supplied.encode(), ("Bearer " + operator_token).encode()):
                    self._error(401, "UNAUTHENTICATED", "Authentication required")
                    return
                if repository_id not in allowed_repository_ids:
                    self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                    return
                with closing(_connect(db_path)) as conn:
                    active = conn.execute("""SELECT 1 FROM repository
                        WHERE github_repo_id=? AND installation_status='ACTIVE'""",
                        (repository_id,)).fetchone()
                if active is None:
                    self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                    return
                try:
                    report = get_report(db_path, repository_id, run_id, attempt)
                except InputError:
                    self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                    return
                fmt = query.get("format", ["json"])[0]
                if fmt == "markdown":
                    self._respond_markdown(200, markdown_report(report))
                    return
                self._respond(200, report)
                return

            user_id = self._authenticate_user()
            if user_id is None:
                self._error(401, "UNAUTHENTICATED", "Valid bearer token required")
                return

            # GET /api/v1/repositories
            if path == "/api/v1/repositories":
                limit = _page_limit(query)
                cursor = query.get("cursor", [None])[0]
                try:
                    c_time, c_id = _decode_cursor(cursor) if cursor else (0, "")
                except InputError as exc:
                    self._error(400, "INVALID_CURSOR", str(exc))
                    return
                with closing(_connect(db_path)) as conn:
                    rows = conn.execute("""SELECT r.id, r.github_repo_id, r.owner, r.name, r.installation_status, r.created_at, u.role
                        FROM repository r JOIN user_role u ON u.repository_id=r.id
                        WHERE u.github_user_id=? AND r.installation_status='ACTIVE'
                        AND (r.created_at > ? OR (r.created_at = ? AND r.id > ?))
                        ORDER BY r.created_at ASC, r.id ASC LIMIT ?""",
                        (user_id, c_time, c_time, c_id, limit + 1)).fetchall()
                items = [{"repository_id": r["id"], "github_repo_id": r["github_repo_id"],
                          "owner": r["owner"], "name": r["name"],
                          "installation_status": r["installation_status"], "role": r["role"]}
                         for r in rows[:limit]]
                next_cursor = _encode_cursor(rows[limit - 1]["created_at"], rows[limit - 1]["id"]) if len(rows) > limit else None
                self._respond(200, {"items": items, "next_cursor": next_cursor})
                return

            # GET /api/v1/repositories/{repo_uuid}/runs
            m = re.fullmatch(r"/api/v1/repositories/([A-Za-z0-9-]+)/runs", path)
            if m:
                repo_uuid = m.group(1)
                try:
                    after = _decode_cursor(query["cursor"][0]) if "cursor" in query else None
                    after_attempt = int(after[1]) if after else 0
                except ValueError:
                    self._error(400, "INVALID_CURSOR", "Invalid or expired cursor")
                    return
                with closing(_connect(db_path)) as conn:
                    repo = conn.execute("""SELECT r.github_repo_id FROM repository r
                        JOIN user_role u ON u.repository_id=r.id
                        WHERE r.id=? AND u.github_user_id=?
                        AND r.installation_status='ACTIVE'""", (repo_uuid, user_id)).fetchone()
                    if repo is None:
                        self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                        return
                    sql = """SELECT github_run_id, attempt_number, conclusion, workflow_id, branch, created_at
                        FROM run_attempt WHERE repository_id=?"""
                    params: list[Any] = [repo["github_repo_id"]]
                    if "conclusion" in query:
                        sql += " AND conclusion=?"
                        params.append(query["conclusion"][0])
                    if "workflow_id" in query and re.fullmatch(r"\d{1,18}", query["workflow_id"][0]):
                        sql += " AND workflow_id=?"
                        params.append(int(query["workflow_id"][0]))
                    if after:
                        sql += " AND (github_run_id < ? OR (github_run_id = ? AND attempt_number < ?))"
                        params += [after[0], after[0], after_attempt]
                    sql += " ORDER BY github_run_id DESC, attempt_number DESC LIMIT ?"
                    limit = _page_limit(query)
                    params.append(limit + 1)
                    runs = [dict(r) for r in conn.execute(sql, params).fetchall()]
                last = runs[limit - 1] if len(runs) > limit else None
                self._respond(200, {"items": runs[:limit], "next_cursor": _encode_cursor(
                    last["github_run_id"], str(last["attempt_number"])) if last else None})
                return

            # GET /api/v1/runs/{run_id}/attempts
            m = re.fullmatch(r"/api/v1/runs/(\d{1,18})/attempts", path)
            if m:
                run_id = int(m.group(1))
                with closing(_connect(db_path)) as conn:
                    rows = conn.execute("""SELECT a.attempt_uuid, a.repository_id, a.github_run_id, a.attempt_number, a.conclusion
                        FROM run_attempt a
                        JOIN repository r ON r.github_repo_id=a.repository_id
                        JOIN user_role u ON u.repository_id=r.id
                        WHERE a.github_run_id=? AND u.github_user_id=?
                        AND r.installation_status='ACTIVE'
                        ORDER BY a.attempt_number DESC""", (run_id, user_id)).fetchall()
                if not rows:
                    self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                    return
                self._respond(200, {"items": [dict(r) for r in rows], "next_cursor": None})
                return

            # GET /api/v1/attempts/{attempt_uuid}
            m = re.fullmatch(r"/api/v1/attempts/([A-Za-z0-9-]+)", path)
            if m:
                att_uuid = m.group(1)
                with closing(_connect(db_path)) as conn:
                    att = conn.execute("SELECT * FROM run_attempt WHERE attempt_uuid=?", (att_uuid,)).fetchone()
                    if att is None or self._authorize_repo(user_id, att["repository_id"], "READER") != "OK":
                        self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                        return
                    analysis = conn.execute("""SELECT id, revision, stage, wait_reason, outcome, updated_at
                        FROM run_analysis WHERE repository_id=? AND github_run_id=? AND attempt_number=?
                        ORDER BY revision DESC LIMIT 1""",
                        (att["repository_id"], att["github_run_id"], att["attempt_number"])).fetchone()
                self._respond(200, {
                    "attempt_id": att["attempt_uuid"],
                    "github_run_id": att["github_run_id"],
                    "attempt_number": att["attempt_number"],
                    "execution_status": att["conclusion"],
                    "analysis": dict(analysis) if analysis else None,
                })
                return

            # GET /api/v1/attempts/{attempt_uuid}/groups
            m = re.fullmatch(r"/api/v1/attempts/([A-Za-z0-9-]+)/groups", path)
            if m:
                att_uuid = m.group(1)
                with closing(_connect(db_path)) as conn:
                    att = conn.execute("SELECT * FROM run_attempt WHERE attempt_uuid=?", (att_uuid,)).fetchone()
                    if att is None or self._authorize_repo(user_id, att["repository_id"], "READER") != "OK":
                        self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                        return
                    groups = conn.execute("""SELECT id, job_id, fingerprint, revision, predecessor_group_id, created_at
                        FROM correlated_group WHERE repository_id=? AND github_run_id=? AND attempt_number=?
                        ORDER BY created_at ASC, id ASC""",
                        (att["repository_id"], att["github_run_id"], att["attempt_number"])).fetchall()
                self._respond(200, {"items": [dict(g) for g in groups], "next_cursor": None})
                return

            # GET /api/v1/attempts/{attempt_uuid}/report
            m = re.fullmatch(r"/api/v1/attempts/([A-Za-z0-9-]+)/report", path)
            if m:
                att_uuid = m.group(1)
                with closing(_connect(db_path)) as conn:
                    att = conn.execute("SELECT * FROM run_attempt WHERE attempt_uuid=?", (att_uuid,)).fetchone()
                if att is None or self._authorize_repo(user_id, att["repository_id"], "READER") != "OK":
                    self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                    return
                try:
                    report = get_report(db_path, att["repository_id"], att["github_run_id"], att["attempt_number"])
                except InputError:
                    self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                    return
                if query.get("format", ["json"])[0] == "markdown":
                    self._respond_markdown(200, markdown_report(report))
                    return
                self._respond(200, report)
                return

            # GET /api/v1/groups/{group_id}/diagnoses
            m = re.fullmatch(r"/api/v1/groups/([A-Za-z0-9-]+)/diagnoses", path)
            if m:
                grp_id = m.group(1)
                with closing(_connect(db_path)) as conn:
                    grp = conn.execute("SELECT * FROM correlated_group WHERE id=?", (grp_id,)).fetchone()
                    if grp is None or self._authorize_repo(user_id, grp["repository_id"], "READER") != "OK":
                        self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                        return
                    diags = conn.execute("""SELECT id, revision, snapshot_id, snapshot_hash
                        FROM diagnosis WHERE repository_id=? AND github_run_id=? AND attempt_number=?
                        ORDER BY revision DESC""",
                        (grp["repository_id"], grp["github_run_id"], grp["attempt_number"])).fetchall()
                self._respond(200, {"items": [dict(d) for d in diags], "next_cursor": None})
                return

            # GET /api/v1/diagnoses/{diagnosis_id}
            m = re.fullmatch(r"/api/v1/diagnoses/([A-Za-z0-9-]+)", path)
            if m:
                diag_id = m.group(1)
                with closing(_connect(db_path)) as conn:
                    diag = conn.execute("SELECT * FROM diagnosis WHERE id=?", (diag_id,)).fetchone()
                    if diag is None or self._authorize_repo(user_id, diag["repository_id"], "READER") != "OK":
                        self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                        return
                    report = json.loads(diag["report_json"])
                self._respond(200, report)
                return

            # GET /api/v1/evidence/{evidence_id}/spans/{span_id}
            m = re.fullmatch(r"/api/v1/evidence/([A-Za-z0-9-]+)/spans/([A-Za-z0-9-]+)", path)
            if m:
                ev_id, span_id = m.group(1), m.group(2)
                with closing(_connect(db_path)) as conn:
                    ev = conn.execute("""SELECT e.id, e.content_hash, e.availability, j.repository_id
                        FROM evidence_version e JOIN job_execution j ON j.id=e.job_id WHERE e.id=?""",
                        (ev_id,)).fetchone()
                    if ev is None or self._authorize_repo(user_id, ev["repository_id"], "READER") != "OK":
                        self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                        return
                    if ev["availability"] == "DELETED":
                        self._respond(200, {"evidence_version_id": ev_id, "span_id": span_id,
                                            "availability": "DELETED", "text": None, "canonical_hash": None})
                        return
                    span = conn.execute("SELECT line_start, line_end, content_hash FROM evidence_span WHERE id=? AND evidence_id=?",
                                        (span_id, ev_id)).fetchone()
                    if span is None:
                        self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                        return
                try:
                    text = get_cited_lines(db_path, ev_id, span["content_hash"],
                                           span["line_start"], span["line_end"])
                except InputError:
                    self._respond(200, {"evidence_version_id": ev_id, "span_id": span_id,
                                        "availability": "DELETED", "text": None, "canonical_hash": None})
                    return
                self._respond(200, {"evidence_version_id": ev_id, "span_id": span_id,
                                    "availability": "AVAILABLE", "text": text,
                                    "canonical_hash": span["content_hash"]})
                return

            self._error(404, "RESOURCE_NOT_FOUND", "Endpoint not found")

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
            if self.path == "/api/v1/webhooks/github":
                length = self.headers.get("Content-Length", "")
                if not length.isdecimal() or int(length) > MAX_WEBHOOK_BYTES:
                    self._error(413, "PAYLOAD_TOO_LARGE", "Payload exceeds limit")
                    return
                self.connection.settimeout(10)
                body = self.rfile.read(int(length))
                try:
                    result = accept_webhook(
                        db_path, body, self.headers.get("X-Hub-Signature-256", ""),
                        self.headers.get("X-GitHub-Delivery", ""),
                        self.headers.get("X-GitHub-Event", ""), secret)
                except InputError:
                    self._error(401, "INVALID_WEBHOOK", "Invalid webhook signature or payload")
                    return
                except ConflictError:
                    self._error(409, "DELIVERY_CONFLICT", "Delivery ID reused with different payload")
                    return
                self._respond(202, result)
                return

            # POST /api/v1/job-evidence (OIDC-authenticated CI job)
            if self.path == "/api/v1/job-evidence":
                auth = self.headers.get("Authorization", "")
                if not auth.startswith("Bearer "):
                    self._error(401, "UNAUTHENTICATED", "OIDC bearer token required")
                    return
                length = self.headers.get("Content-Length", "")
                if not length.isdecimal() or int(length) > MAX_WEBHOOK_BYTES:
                    self._error(413, "PAYLOAD_TOO_LARGE", "Payload exceeds limit")
                    return
                raw_body = self.rfile.read(int(length))
                payload_kind = self.headers.get("X-TraceRoot-Payload-Kind", "CHECKOUT_ATTESTATION")
                try:
                    result = submit_job_evidence(
                        db_path, auth[7:], payload_kind, raw_body,
                        expected_audience=oidc_audience, key_resolver=oidc_key_resolver,
                    )
                except ConflictError as exc:
                    self._error(409, "IDEMPOTENCY_CONFLICT", str(exc))
                    return
                except InputError as exc:
                    self._error(401, "UNAUTHENTICATED", str(exc))
                    return
                self._respond(202, result)
                return

            # POST /api/v1/auth/github/exchange (GitHub OAuth code -> session token + role sync)
            if self.path == "/api/v1/auth/github/exchange":
                try:
                    body = self._read_json_body()
                except (InputError, ConflictError) as exc:
                    self._error(400, "INVALID_INPUT", str(exc))
                    return
                code = body.get("code")
                if not isinstance(code, str) or not code:
                    self._error(400, "INVALID_INPUT", "OAuth code is required")
                    return
                from .oauth import GitHubOAuthClient, exchange_oauth_session
                try:
                    client = oauth_client or GitHubOAuthClient.from_environment()
                    session = exchange_oauth_session(db_path, client, code)
                except InputError as exc:
                    self._error(401, "UNAUTHENTICATED", str(exc))
                    return
                self._respond(200, session)
                return

            user_id = self._authenticate_user()
            if user_id is None:
                self._error(401, "UNAUTHENTICATED", "Valid bearer token required")
                return

            # POST /api/v1/attempts/{attempt_uuid}/analyses
            m = re.fullmatch(r"/api/v1/attempts/([A-Za-z0-9-]+)/analyses", self.path)
            if m:
                att_uuid = m.group(1)
                idem_key = self.headers.get("Idempotency-Key", "")
                if not idem_key:
                    self._error(400, "MISSING_IDEMPOTENCY_KEY", "Idempotency-Key header is required")
                    return
                try:
                    body = self._read_json_body()
                except (InputError, ConflictError) as exc:
                    self._error(400, "INVALID_INPUT", str(exc))
                    return
                body_hash = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
                try:
                    status_code, payload = create_analysis_operation_atomic(
                        db_path, att_uuid, idem_key, body_hash, user_id,
                        trigger_reason=str(body.get("reason", "MANUAL_REQUEST"))[:64],
                        analysis_profile=str(body.get("analysis_profile", "DETERMINISTIC"))[:64],
                    )
                except InputError:
                    self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                    return
                except PermissionError:
                    self._error(403, "FORBIDDEN", "Maintainer role required")
                    return
                except ConflictError as exc:
                    self._error(409, "IDEMPOTENCY_CONFLICT", str(exc))
                    return
                self._respond(status_code, payload)
                return

            # POST /api/v1/diagnoses/{diagnosis_id}/feedback
            m = re.fullmatch(r"/api/v1/diagnoses/([A-Za-z0-9-]+)/feedback", self.path)
            if m:
                diag_id = m.group(1)
                try:
                    body = self._read_json_body()
                except (InputError, ConflictError) as exc:
                    self._error(400, "INVALID_INPUT", str(exc))
                    return
                fb_type = body.get("feedback_type")
                if not isinstance(body.get("claim_id"), (str, type(None))):
                    self._error(400, "INVALID_INPUT", "claim_id must be a string")
                    return
                if not isinstance(fb_type, str) or fb_type not in {"CORRECT", "INCORRECT", "PARTIAL"}:
                    self._error(400, "INVALID_INPUT", "Invalid feedback_type")
                    return
                comment = redact(str(body.get("comment", "")))[:1000]
                with closing(_connect(db_path)) as conn, conn:
                    diag = conn.execute("SELECT repository_id FROM diagnosis WHERE id=?", (diag_id,)).fetchone()
                    if diag is None:
                        self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                        return
                    authz = self._authorize_repo(user_id, diag["repository_id"], "MAINTAINER")
                    if authz == "NOT_FOUND":
                        self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                        return
                    if authz == "FORBIDDEN":
                        self._error(403, "FORBIDDEN", "Maintainer role required")
                        return
                    fb_id = str(uuid.uuid4())
                    now = int(time.time())
                    conn.execute("""INSERT INTO diagnosis_feedback VALUES (?,?,?,?,?,?,?)""",
                                 (fb_id, diag_id, user_id, fb_type, body.get("claim_id"), comment, now))
                    record_audit_event(conn, diag["repository_id"], "FEEDBACK_SUBMITTED",
                                       str(user_id), fb_id, {"diagnosis_id": diag_id, "feedback_type": fb_type})
                self._respond(201, {"feedback_id": fb_id, "created_at": now})
                return

            # POST /api/v1/evidence/{evidence_id}/delete
            m = re.fullmatch(r"/api/v1/evidence/([A-Za-z0-9-]+)/delete", self.path)
            if m:
                ev_id = m.group(1)
                try:
                    body = self._read_json_body()
                except (InputError, ConflictError) as exc:
                    self._error(400, "INVALID_INPUT", str(exc))
                    return
                with closing(_connect(db_path)) as conn:
                    ev = conn.execute("""SELECT j.repository_id FROM evidence_version e
                        JOIN job_execution j ON j.id=e.job_id WHERE e.id=?""", (ev_id,)).fetchone()
                if ev is None:
                    self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                    return
                authz = self._authorize_repo(user_id, ev["repository_id"], "TENANT_ADMIN")
                if authz == "NOT_FOUND":
                    self._error(404, "RESOURCE_NOT_FOUND", "Resource not found")
                    return
                if authz == "FORBIDDEN":
                    self._error(403, "FORBIDDEN", "Tenant admin role required")
                    return
                reason = str(body.get("reason", "PRIVACY_REQUEST"))
                try:
                    affected = delete_evidence(db_path, ev_id, reason)
                except InputError as exc:
                    self._error(400, "INVALID_INPUT", str(exc))
                    return
                self._respond(200, {"evidence_id": ev_id, "affected_snapshots": affected,
                                    "vacuumed": vacuum_database(db_path)})
                return

            self._error(404, "RESOURCE_NOT_FOUND", "Endpoint not found")

        def _respond_markdown(self, status: int, content: str) -> None:
            encoded = content.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/markdown; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(encoded)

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
                                   os.environ.get("TRACEROOT_OPERATOR_TOKEN", ""), allowed,
                                   oidc_audience=os.environ.get("TRACEROOT_OIDC_AUDIENCE") or "traceroot")
    try:
        server.serve_forever()
    finally:
        server.server_close()
