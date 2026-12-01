"""Signed GitHub webhook intake and a small durable local work queue."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from .core import ConflictError, InputError, _connect, ingest_fixture, record_audit_event
from .github import GitHubClient, GitHubError, InstallationRevokedError, RateLimitError


MAX_WEBHOOK_BYTES = 1_000_000
MAX_ATTEMPTS = 3
LEASE_SECONDS = 120
_DELIVERY = re.compile(r"^[A-Za-z0-9-]{1,100}$")


def workflow_allowed(workflow_id: Any) -> bool:
    raw = os.environ.get("TRACEROOT_ALLOWED_WORKFLOW_IDS", "")
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts or any(not part.isdecimal() or int(part) <= 0 for part in parts):
        return False
    return isinstance(workflow_id, int) and not isinstance(workflow_id, bool) and workflow_id in {int(part) for part in parts}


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
    if event == "installation":
        try:
            payload = json.loads(body)
            action = payload["action"]
            inst_id = str(payload["installation"]["id"])
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise InputError("Invalid installation webhook shape") from exc
        if action in {"deleted", "suspend"}:
            with closing(_connect(db_path)) as conn, conn:
                repos = conn.execute("SELECT github_repo_id FROM repository WHERE installation_id=?",
                                     (inst_id,)).fetchall()
                conn.execute("UPDATE repository SET installation_status='REVOKED' WHERE installation_id=?",
                             (inst_id,))
                conn.execute("DELETE FROM user_role WHERE repository_id IN "
                             "(SELECT id FROM repository WHERE installation_id=?)", (inst_id,))
                for r in repos:
                    conn.execute("UPDATE work_item SET status='FAILED', lease_until=NULL, last_error='INSTALLATION_REVOKED' WHERE repository_id=? AND status IN ('PENDING','IN_PROGRESS')",
                                 (r["github_repo_id"],))
                    conn.execute("UPDATE run_analysis SET outcome='CANCELLED', wait_reason=NULL WHERE repository_id=? AND stage!='PUBLISHED'",
                                 (r["github_repo_id"],))
                    record_audit_event(conn, r["github_repo_id"], "INSTALLATION_REVOKED", "webhook", inst_id, {"action": action})
            return {"status": "INSTALLATION_REVOKED", "installation_id": inst_id}
        return {"status": "IGNORED_ACTION"}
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
        workflow_id = payload["workflow_run"]["workflow_id"]
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise InputError("Invalid workflow_run webhook shape") from exc
    if action != "completed":
        return {"status": "IGNORED_ACTION"}
    if not workflow_allowed(workflow_id):
        return {"status": "IGNORED_WORKFLOW"}
    if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0
           for value in (repository_id, run_id, attempt)):
        raise InputError("Invalid webhook identity")
    if not all(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.-]+", value)
               for value in (owner, repo)):
        raise InputError("Invalid repository name")
    digest = hashlib.sha256(body).hexdigest()
    with closing(_connect(db_path)) as conn:
        with conn:
            registered = conn.execute("""SELECT owner, name FROM repository
                WHERE github_repo_id=? AND installation_status='ACTIVE'""",
                (repository_id,)).fetchone()
            if (registered is None or registered["owner"].casefold() != owner.casefold()
                    or registered["name"].casefold() != repo.casefold()):
                return {"status": "IGNORED_REPOSITORY"}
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
        row = conn.execute("""SELECT w.id,w.repository_id,w.github_run_id,w.attempt_number,w.owner,w.repo,w.attempts
            FROM work_item w
            JOIN repository r ON r.github_repo_id=w.repository_id
            WHERE ((w.status='PENDING' AND w.not_before<=?) OR
                   (w.status='IN_PROGRESS' AND w.lease_until<=?))
              AND r.installation_status='ACTIVE'
            ORDER BY w.not_before,w.id LIMIT 1""", (now, now)).fetchone()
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
        if not workflow_allowed(fixture.get("workflow_id")):
            raise InputError("Workflow is not allowlisted")
        report = ingest_fixture(db_path, fixture, authenticated_source=True)
    except InstallationRevokedError:
        with closing(_connect(db_path)) as conn, conn:
            conn.execute("UPDATE repository SET installation_status='REVOKED' WHERE github_repo_id=?",
                         (item["repository_id"],))
            conn.execute("DELETE FROM user_role WHERE repository_id IN "
                         "(SELECT id FROM repository WHERE github_repo_id=?)",
                         (item["repository_id"],))
            updated = conn.execute("""UPDATE work_item SET status='FAILED', lease_until=NULL,
                last_error='INSTALLATION_REVOKED' WHERE id=? AND status='IN_PROGRESS' AND lease_until=?""",
                (item["id"], claim_lease_until))
            conn.execute("""UPDATE work_item SET status='FAILED', lease_until=NULL,
                last_error='INSTALLATION_REVOKED' WHERE repository_id=? AND id<>?
                AND status IN ('PENDING','IN_PROGRESS')""",
                (item["repository_id"], item["id"]))
            conn.execute("""UPDATE run_analysis SET outcome='CANCELLED', wait_reason=NULL
                WHERE repository_id=? AND stage!='PUBLISHED'""",
                (item["repository_id"],))
            record_audit_event(conn, item["repository_id"], "INSTALLATION_REVOKED", "worker", item["id"], {})
        return {"status": "INSTALLATION_REVOKED" if updated.rowcount else "LEASE_LOST", "work_id": item["id"]}
    except RateLimitError as exc:
        with closing(_connect(db_path)) as conn, conn:
            updated = conn.execute("""UPDATE work_item SET status='PENDING', not_before=?, lease_until=NULL,
                last_error='GITHUB_RATE_LIMIT' WHERE id=? AND status='IN_PROGRESS' AND lease_until=?""",
                (int(time.time()) + exc.retry_after, item["id"], claim_lease_until))
        return {"status": "RATE_LIMITED" if updated.rowcount else "LEASE_LOST",
                "work_id": item["id"], "retry_after": exc.retry_after}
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


def reconcile_repository(db_path: str | Path, owner: str, repo: str, token: str, *,
                         repository_id: int | None = None,
                         client_factory: Callable[[str], Any] = GitHubClient,
                         per_page: int = 30,
                         max_pages: int = 10) -> dict[str, Any]:
    """Bounded paginated reconciliation discovering missed completed runs and queueing missing attempts."""
    if not token:
        raise InputError("GitHub token is required for reconciliation")
    if per_page < 1 or per_page > 100 or max_pages < 1:
        raise InputError("Invalid pagination bounds")
    with closing(_connect(db_path)) as conn:
        registered = conn.execute("""SELECT github_repo_id FROM repository
            WHERE owner=? COLLATE NOCASE AND name=? COLLATE NOCASE
            AND installation_status='ACTIVE'""",
            (owner, repo)).fetchone()
    if registered is None or (repository_id is not None and
                              repository_id != registered["github_repo_id"]):
        raise InputError("Repository is not registered and active")
    registered_id = registered["github_repo_id"]
    if not os.environ.get("TRACEROOT_ALLOWED_WORKFLOW_IDS"):
        raise InputError("TRACEROOT_ALLOWED_WORKFLOW_IDS is required for reconciliation")
    client = client_factory(token)
    scanned = 0
    queued = 0
    already_present = 0
    pages_scanned = 0
    truncated = False
    now = int(time.time())
    with closing(_connect(db_path)) as conn, conn:
        for page in range(1, max_pages + 1):
            runs = client.list_completed_runs(owner, repo, per_page=per_page, page=page)
            pages_scanned += 1
            if not runs:
                break
            for run in runs:
                scanned += 1
                run_id = run.get("id")
                attempt = run.get("run_attempt", 1)
                repo_id = run.get("repository", {}).get("id")
                if not workflow_allowed(run.get("workflow_id")):
                    continue
                if (not isinstance(run_id, int) or isinstance(run_id, bool)
                        or not isinstance(attempt, int) or isinstance(attempt, bool)
                        or not isinstance(repo_id, int) or isinstance(repo_id, bool)
                        or repo_id != registered_id):
                    continue
                exists = conn.execute("""SELECT 1 FROM run_attempt
                    WHERE repository_id=? AND github_run_id=? AND attempt_number=?""",
                    (repo_id, run_id, attempt)).fetchone()
                if exists:
                    already_present += 1
                    continue
                cur = conn.execute("""INSERT OR IGNORE INTO work_item
                    (id,repository_id,github_run_id,attempt_number,owner,repo,status,not_before,command_kind)
                    VALUES (?,?,?,?,?,?,?,?,'RECONCILE_ATTEMPT')""",
                    (str(uuid.uuid4()), repo_id, run_id, attempt, owner, repo, "PENDING", now))
                if cur.rowcount:
                    queued += 1
            if len(runs) < per_page:
                break
            if page == max_pages:
                truncated = True
    return {"status": "RECONCILED", "scanned": scanned, "queued": queued,
            "already_present": already_present, "pages_scanned": pages_scanned,
            "truncated": truncated}
