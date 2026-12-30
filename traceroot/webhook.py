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

from .core import (ConflictError, InputError, _connect, expire_evidence, ingest_fixture,
                   record_audit_event)
from .github import (CredentialsRejectedError, GitHubClient, GitHubError,
                     InstallationRevokedError, RateLimitError)


MAX_WEBHOOK_BYTES = 1_000_000
MAX_ATTEMPTS = 3
LEASE_SECONDS = 120
CREDENTIAL_RETRY_SECONDS = 30
# Reconciliation scans the newest DEFAULT_RECONCILE_PER_PAGE * DEFAULT_RECONCILE_MAX_PAGES
# completed runs of the repository (all workflows; non-allowlisted ones are skipped).
DEFAULT_RECONCILE_PER_PAGE = 30
DEFAULT_RECONCILE_MAX_PAGES = 10
RETENTION_INTERVAL_SECONDS = 86_400
# Transient failures that reconciliation may re-arm; revocation and invalid input stay terminal.
_TERMINAL_ERRORS = ("INSTALLATION_REVOKED", "INVALID_INPUT")
_DELIVERY = re.compile(r"^[A-Za-z0-9-]{1,100}$")


def workflow_allowed(workflow_id: Any) -> bool:
    raw = os.environ.get("TRACEROOT_ALLOWED_WORKFLOW_IDS", "")
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    if not parts or any(not part.isdecimal() or int(part) <= 0 for part in parts):
        return False
    return isinstance(workflow_id, int) and not isinstance(workflow_id, bool) and workflow_id in {int(part) for part in parts}


def revoke_installation(conn: Any, installation_id: str, *, actor: str, action: str,
                        repository_ids: list[int] | None = None) -> list[int]:
    """Revoke registered repositories of one installation inside the caller's transaction.

    Marks repositories REVOKED, removes user roles, terminates queued work and
    cancels unpublished analyses. Published reports stay stored but are hidden by
    the ACTIVE checks in the API. An audit entry is written per repository.
    With ``repository_ids`` only those repositories are revoked; a repository
    registered without an installation ID matches by repository ID alone.
    """
    if repository_ids is None:
        rows = conn.execute("""SELECT github_repo_id FROM repository
            WHERE installation_id=? AND installation_status='ACTIVE'""", (installation_id,)).fetchall()
    else:
        marks = ",".join("?" * len(repository_ids))
        rows = conn.execute(f"""SELECT github_repo_id FROM repository
            WHERE github_repo_id IN ({marks}) AND installation_status='ACTIVE'
            AND (installation_id=? OR installation_id IS NULL)""",
            (*repository_ids, installation_id)).fetchall()
    revoked = [row["github_repo_id"] for row in rows]
    for repo_id in revoked:
        conn.execute("UPDATE repository SET installation_status='REVOKED' WHERE github_repo_id=?", (repo_id,))
        conn.execute("DELETE FROM user_role WHERE repository_id IN "
                     "(SELECT id FROM repository WHERE github_repo_id=?)", (repo_id,))
        conn.execute("""UPDATE work_item SET status='FAILED', lease_until=NULL,
            last_error='INSTALLATION_REVOKED' WHERE repository_id=? AND status IN ('PENDING','IN_PROGRESS')""",
            (repo_id,))
        conn.execute("""UPDATE run_analysis SET outcome='CANCELLED', wait_reason=NULL
            WHERE repository_id=? AND stage!='PUBLISHED'""", (repo_id,))
        record_audit_event(conn, repo_id, "INSTALLATION_REVOKED", actor, installation_id, {"action": action})
    return revoked


def accept_webhook(db_path: str | Path, body: bytes, signature: str,
                   delivery_id: str, event: str, secret: str) -> dict[str, Any]:
    if not secret:
        raise InputError("Webhook secret is required")
    if not isinstance(body, bytes) or len(body) > MAX_WEBHOOK_BYTES:
        raise InputError("Webhook body exceeds limit")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        raise InputError("Invalid webhook signature")
    if not _DELIVERY.fullmatch(delivery_id):
        raise InputError("Invalid delivery ID")
    if event in ("installation", "installation_repositories"):
        try:
            payload = json.loads(body)
            action = payload["action"]
            inst_id = payload["installation"]["id"]
            if isinstance(inst_id, bool) or not isinstance(inst_id, int) or inst_id <= 0:
                raise ValueError("installation id")
            removed = payload.get("repositories_removed") or []
            removed_ids = [repo["id"] for repo in removed]
            if any(isinstance(rid, bool) or not isinstance(rid, int) or rid <= 0 for rid in removed_ids):
                raise ValueError("repository id")
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise InputError("Invalid installation webhook shape") from exc
        if event == "installation" and action in {"deleted", "suspend"}:
            with closing(_connect(db_path)) as conn, conn:
                revoked = revoke_installation(conn, str(inst_id), actor="webhook", action=action)
            return {"status": "INSTALLATION_REVOKED", "installation_id": str(inst_id),
                    "repositories_revoked": revoked}
        if event == "installation_repositories" and action == "removed" and removed_ids:
            with closing(_connect(db_path)) as conn, conn:
                revoked = revoke_installation(conn, str(inst_id), actor="webhook", action=action,
                                              repository_ids=removed_ids)
            return {"status": "REPOSITORIES_REVOKED", "installation_id": str(inst_id),
                    "repositories_revoked": revoked}
        # created/unsuspend/added never re-activate a revoked repository automatically.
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
        installation = payload.get("installation")
        payload_installation = installation.get("id") if isinstance(installation, dict) else None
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
            registered = conn.execute("""SELECT owner, name, installation_id FROM repository
                WHERE github_repo_id=? AND installation_status='ACTIVE'""",
                (repository_id,)).fetchone()
            if (registered is None or registered["owner"].casefold() != owner.casefold()
                    or registered["name"].casefold() != repo.casefold()):
                return {"status": "IGNORED_REPOSITORY"}
            # A repository registered with an installation ID accepts deliveries
            # only from that installation.
            if registered["installation_id"] is not None and (
                    isinstance(payload_installation, bool) or not isinstance(payload_installation, int)
                    or str(payload_installation) != registered["installation_id"]):
                return {"status": "IGNORED_INSTALLATION"}
            prior = conn.execute("SELECT payload_hash FROM webhook_delivery WHERE delivery_id=?",
                                 (delivery_id,)).fetchone()
            if prior:
                if prior[0] != digest:
                    raise ConflictError("Delivery ID reused with different payload")
                existing = conn.execute("""SELECT id, status FROM work_item WHERE repository_id=?
                    AND github_run_id=? AND attempt_number=?""",
                    (repository_id, run_id, attempt)).fetchone()
                return {"status": "DUPLICATE_DELIVERY",
                        "work_id": existing["id"] if existing else None,
                        "work_status": existing["status"] if existing else None}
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
        # A crash skips the retry handling below, so an expired lease is capped here.
        abandoned = conn.execute("""UPDATE work_item SET status='FAILED', lease_until=NULL,
            last_error='WORKER_CRASHED' WHERE status='IN_PROGRESS' AND lease_until<=? AND attempts>=?""",
            (now, MAX_ATTEMPTS)).rowcount
        row = conn.execute("""SELECT w.id,w.repository_id,w.github_run_id,w.attempt_number,w.owner,w.repo,w.attempts
            FROM work_item w
            JOIN repository r ON r.github_repo_id=w.repository_id
            WHERE ((w.status='PENDING' AND w.not_before<=?) OR
                   (w.status='IN_PROGRESS' AND w.lease_until<=?))
              AND r.installation_status='ACTIVE'
            ORDER BY w.not_before,w.id LIMIT 1""", (now, now)).fetchone()
        if row is None:
            conn.commit()
            return {"status": "ABANDONED", "count": abandoned} if abandoned else {"status": "IDLE"}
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
    except CredentialsRejectedError:
        # 401: usually an expired or rotated token. Requeue with bounded retries;
        # revocation is decided by the installation webhook or a failed token mint.
        status = "FAILED" if item["attempts"] + 1 >= MAX_ATTEMPTS else "PENDING"
        with closing(_connect(db_path)) as conn, conn:
            updated = conn.execute("""UPDATE work_item SET status=?, not_before=?, lease_until=NULL,
                last_error='GITHUB_CREDENTIALS_REJECTED' WHERE id=? AND status='IN_PROGRESS' AND lease_until=?""",
                (status, int(time.time()) + CREDENTIAL_RETRY_SECONDS, item["id"], claim_lease_until))
        return {"status": ("CREDENTIALS_REJECTED" if status == "PENDING" else "FAILED")
                if updated.rowcount else "LEASE_LOST", "work_id": item["id"],
                "error": "GITHUB_CREDENTIALS_REJECTED"}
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
                         per_page: int = DEFAULT_RECONCILE_PER_PAGE,
                         max_pages: int = DEFAULT_RECONCILE_MAX_PAGES) -> dict[str, Any]:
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
    rearmed = 0
    already_present = 0
    pages_scanned = 0
    truncated = False
    now = int(time.time())
    # Fetch every page before opening the write transaction: webhooks need the database meanwhile.
    found: list[dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        runs = client.list_completed_runs(owner, repo, per_page=per_page, page=page)
        pages_scanned += 1
        found.extend(runs)
        if len(runs) < per_page:
            break
        if page == max_pages:
            truncated = True
    with closing(_connect(db_path)) as conn, conn:
        for run in found:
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
                continue
            # A delivered attempt whose work exhausted transient retries (for
            # example during API downtime) is re-armed once it is still missing.
            cur = conn.execute(f"""UPDATE work_item SET status='PENDING', attempts=0,
                not_before=?, lease_until=NULL, last_error=NULL, command_kind='RECONCILE_ATTEMPT'
                WHERE repository_id=? AND github_run_id=? AND attempt_number=?
                AND status='FAILED' AND COALESCE(last_error,'') NOT IN ({",".join("?" * len(_TERMINAL_ERRORS))})""",
                (now, repo_id, run_id, attempt, *_TERMINAL_ERRORS))
            if cur.rowcount:
                rearmed += 1
    return {"status": "RECONCILED", "scanned": scanned, "queued": queued, "rearmed": rearmed,
            "already_present": already_present, "pages_scanned": pages_scanned,
            "truncated": truncated}


def run_work_loop(db_path: str | Path, *, token_source: Callable[[], str],
                  invalidate_token: Callable[[], None] | None = None,
                  installation_id: str | None = None,
                  reconcile_interval: int = 0,
                  client_factory: Callable[[str], Any] = GitHubClient,
                  emit: Callable[[dict[str, Any]], None] = lambda event: None,
                  sleep: Callable[[float], None] = time.sleep,
                  clock: Callable[[], float] = time.time,
                  max_iterations: int | None = None) -> None:
    """Process queued attempts, rotate tokens, reconcile and expire old evidence.

    * A 401 on an attempt drops the cached token so the next claim mints a new one.
    * A refused token mint (404/403) is observed revocation: repositories of
      ``installation_id`` are revoked and no further fetch is attempted for them.
    * Other token or reconciliation errors are reported and retried with backoff
      instead of crashing the container into a restart loop.
    * ``reconcile_interval`` > 0 scans every active registered repository at most
      that often (see ``DEFAULT_RECONCILE_*`` for the per-scan window).
    * Evidence past its repository's retention period is deleted at start and daily.
    """
    from .app_auth import AppAuthenticationError, InstallationUnavailableError
    from .server import vacuum_database

    next_reconcile = clock() if reconcile_interval > 0 else None
    next_expiry = clock()
    auth_failures = 0
    iterations = 0
    while max_iterations is None or iterations < max_iterations:
        iterations += 1
        if clock() >= next_expiry:
            next_expiry = clock() + RETENTION_INTERVAL_SECONDS
            if expired := expire_evidence(db_path, int(clock())):
                emit({"status": "EVIDENCE_EXPIRED", "count": expired, "vacuumed": vacuum_database(db_path)})
        try:
            token = token_source()
        except InstallationUnavailableError as exc:
            revoked: list[int] = []
            if installation_id:
                with closing(_connect(db_path)) as conn, conn:
                    revoked = revoke_installation(conn, installation_id, actor="worker-token-mint",
                                                  action="token_mint_refused")
            emit({"status": "INSTALLATION_UNAVAILABLE", "error": str(exc),
                  "repositories_revoked": revoked})
            sleep(60)
            continue
        except AppAuthenticationError as exc:
            auth_failures += 1
            emit({"status": "TOKEN_UNAVAILABLE", "error": str(exc)})
            sleep(min(300, 5 * 2 ** min(auth_failures, 6)))
            continue
        auth_failures = 0
        if next_reconcile is not None and clock() >= next_reconcile:
            next_reconcile = clock() + reconcile_interval
            with closing(_connect(db_path)) as conn:
                repos = conn.execute("""SELECT owner, name, github_repo_id FROM repository
                    WHERE installation_status='ACTIVE' ORDER BY github_repo_id""").fetchall()
            for repo in repos:
                try:
                    result = reconcile_repository(db_path, repo["owner"], repo["name"], token,
                                                  repository_id=repo["github_repo_id"],
                                                  client_factory=client_factory)
                    emit({"status": "RECONCILED", "repository_id": repo["github_repo_id"],
                          **{k: result[k] for k in ("scanned", "queued", "rearmed", "truncated")}})
                except CredentialsRejectedError:
                    if invalidate_token:
                        invalidate_token()
                    emit({"status": "RECONCILE_FAILED", "repository_id": repo["github_repo_id"],
                          "error": "CredentialsRejectedError"})
                except (GitHubError, InputError, OSError) as exc:
                    emit({"status": "RECONCILE_FAILED", "repository_id": repo["github_repo_id"],
                          "error": type(exc).__name__})
        outcome = work_once(db_path, token, client_factory)
        if outcome.get("error") == "GITHUB_CREDENTIALS_REJECTED" and invalidate_token:
            invalidate_token()
        if outcome["status"] != "IDLE":
            emit(outcome)
        sleep(5 if outcome["status"] == "IDLE" else 1)
