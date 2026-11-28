"""Signed GitHub webhook intake and a small durable local work queue."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from .core import ConflictError, InputError, _connect, ingest_fixture
from .github import GitHubClient, GitHubError


MAX_WEBHOOK_BYTES = 1_000_000
MAX_ATTEMPTS = 3
LEASE_SECONDS = 120
_DELIVERY = re.compile(r"^[A-Za-z0-9-]{1,100}$")


def accept_webhook(db_path: str | Path, body: bytes, signature: str,
                   delivery_id: str, event: str, secret: str) -> dict[str, Any]:
    if not secret:
        raise InputError("Webhook secret is required")
    if not isinstance(body, bytes) or len(body) > MAX_WEBHOOK_BYTES:
        raise InputError("Webhook body exceeds limit")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise InputError("Invalid webhook signature")
    if not _DELIVERY.fullmatch(delivery_id):
        raise InputError("Invalid delivery ID")
    if event != "workflow_run":
        return {"status": "IGNORED_EVENT"}
    try:
        payload = json.loads(body)
        action = payload["action"]
        repository_id = payload["repository"]["id"]
        owner = payload["repository"]["owner"]["login"]
        repo = payload["repository"]["name"]
        run_id = payload["workflow_run"]["id"]
        attempt = payload["workflow_run"]["run_attempt"]
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise InputError("Invalid workflow_run webhook shape") from exc
    if action != "completed":
        return {"status": "IGNORED_ACTION"}
    if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0
           for value in (repository_id, run_id, attempt)):
        raise InputError("Invalid webhook identity")
    if not all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", value)
               for value in (owner, repo)):
        raise InputError("Invalid repository name")
    digest = hashlib.sha256(body).hexdigest()
    with closing(_connect(db_path)) as conn:
        with conn:
            prior = conn.execute("SELECT payload_hash FROM webhook_delivery WHERE delivery_id=?",
                                 (delivery_id,)).fetchone()
            if prior:
                if prior[0] != digest:
                    raise ConflictError("Delivery ID reused with different payload")
                return {"status": "DUPLICATE_DELIVERY"}
            conn.execute("INSERT INTO webhook_delivery VALUES (?,?,?,?,?,?)",
                         (delivery_id, digest, repository_id, run_id, attempt, int(time.time())))
            work_id = str(uuid.uuid4())
            conn.execute("""INSERT OR IGNORE INTO work_item
                (id,repository_id,github_run_id,attempt_number,owner,repo,status,not_before)
                VALUES (?,?,?,?,?,?,?,?)""",
                (work_id, repository_id, run_id, attempt, owner, repo, "PENDING", int(time.time())))
            row = conn.execute("""SELECT id FROM work_item WHERE repository_id=?
                AND github_run_id=? AND attempt_number=?""", (repository_id, run_id, attempt)).fetchone()
            return {"status": "QUEUED", "work_id": row[0]}


def work_once(db_path: str | Path, token: str,
              client_factory: Callable[[str], Any] = GitHubClient) -> dict[str, Any]:
    if not token:
        raise InputError("TRACEROOT_GITHUB_TOKEN is required before claiming work")
    now = int(time.time())
    with closing(_connect(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("""SELECT id,repository_id,github_run_id,attempt_number,owner,repo,attempts
            FROM work_item WHERE
            (status='PENDING' AND not_before<=?) OR
            (status='IN_PROGRESS' AND lease_until<=?)
            ORDER BY not_before,id LIMIT 1""", (now, now)).fetchone()
        if row is None:
            conn.commit()
            return {"status": "IDLE"}
        claim_lease_until = now + LEASE_SECONDS
        conn.execute("""UPDATE work_item SET status='IN_PROGRESS', attempts=attempts+1,
            lease_until=? WHERE id=?""", (claim_lease_until, row["id"]))
        conn.commit()
        item = dict(row)
    try:
        fixture = client_factory(token).collect_attempt(
            item["owner"], item["repo"], item["github_run_id"], item["attempt_number"])
        if (fixture["repository_id"], fixture["github_run_id"], fixture["attempt_number"]) != (
                item["repository_id"], item["github_run_id"], item["attempt_number"]):
            raise GitHubError("Webhook and API execution identity mismatch")
        report = ingest_fixture(db_path, fixture, authenticated_source=True)
    except (GitHubError, OSError) as exc:
        status = "FAILED" if item["attempts"] + 1 >= MAX_ATTEMPTS else "PENDING"
        with closing(_connect(db_path)) as conn, conn:
            updated = conn.execute("""UPDATE work_item SET status=?, not_before=?, lease_until=NULL,
                last_error=? WHERE id=? AND status='IN_PROGRESS' AND lease_until=?""",
                (status, int(time.time()) + min(60 * (2 ** item["attempts"]), 600),
                 type(exc).__name__, item["id"], claim_lease_until))
        return {"status": status if updated.rowcount else "LEASE_LOST", "work_id": item["id"]}
    except (InputError, ConflictError):
        with closing(_connect(db_path)) as conn, conn:
            updated = conn.execute("""UPDATE work_item SET status='FAILED', lease_until=NULL,
                last_error='INVALID_INPUT' WHERE id=? AND status='IN_PROGRESS' AND lease_until=?""",
                (item["id"], claim_lease_until))
        return {"status": "FAILED" if updated.rowcount else "LEASE_LOST", "work_id": item["id"]}
    with closing(_connect(db_path)) as conn, conn:
        updated = conn.execute("""UPDATE work_item SET status='COMPLETED', lease_until=NULL,
            last_error=NULL WHERE id=? AND status='IN_PROGRESS' AND lease_until=?""",
            (item["id"], claim_lease_until))
    return {"status": "COMPLETED" if updated.rowcount else "LEASE_LOST", "work_id": item["id"],
            "diagnosis_id": report["diagnosis_id"]}
