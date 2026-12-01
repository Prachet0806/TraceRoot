"""Fixture ingestion and deterministic, evidence-linked reports.

This module intentionally has no network or model calls. Raw fixture logs are held in
memory only while they are redacted; SQLite receives canonical redacted text.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any


MAX_LOG_BYTES = 2_000_000
SCHEMA_VERSION = 4
PARSER_VERSION = "python-pytest-1"
REDACTION_VERSION = "patterns-2"


class InputError(ValueError):
    pass


class ConflictError(ValueError):
    pass


class QuarantineError(InputError):
    pass


_SECRET_PATTERNS = (
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"\b(?:xox[baprs]-[A-Za-z0-9-]{10,}|sk_(?:live|test)_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{35})\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?im)\b(Authorization\s*:\s*(?:Bearer|Basic|Token)\s+)[^\s,;]+"),
    re.compile(r"(?im)\b((?:token|password|passwd|secret|api[_-]?key|apikey|access[_-]?token|client[_-]?secret|private[_-]?key)\s*[:=]\s*)[^\s,;\"']+"),
    re.compile(r"(?i)([?&](?:token|access_token|api_key|sig|signature|X-Amz-Signature|X-Amz-Credential)=)[^&\s]+"),
    re.compile(r"(?i)(https?://)[^\s/@:]+:[^\s/@]+@"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----[\s\S]*?-----END (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----"),
)


def redact(value: str) -> str:
    """Redact known credential shapes before any parser sees the content.

    Applies bounded text checks and pattern redaction across tokens, JWTs,
    authorization headers, query parameters, URL userinfo, and private keys.
    """
    if not isinstance(value, str):
        raise InputError("Expected text evidence")
    if "\x00" in value or len(value.encode("utf-8")) > MAX_LOG_BYTES:
        raise InputError("Log contains NUL or exceeds the size limit")
    result = value
    result = _SECRET_PATTERNS[0].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[1].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[2].sub("[REDACTED]", result)
    result = _SECRET_PATTERNS[3].sub("[REDACTED_JWT]", result)
    result = _SECRET_PATTERNS[4].sub(lambda m: m.group(1) + "[REDACTED]", result)
    result = _SECRET_PATTERNS[5].sub(lambda m: m.group(1) + "[REDACTED]", result)
    result = _SECRET_PATTERNS[6].sub(lambda m: m.group(1) + "[REDACTED]", result)
    result = _SECRET_PATTERNS[7].sub(lambda m: m.group(1) + "[REDACTED]@", result)
    result = _SECRET_PATTERNS[8].sub("[REDACTED PRIVATE KEY]", result)
    return result


def redact_structure(value: Any, *, _depth: int = 0) -> Any:
    """Recursively redact nested structured metadata (dicts, lists, strings)."""
    if _depth > 20:
        raise InputError("Structured metadata exceeds nesting limit")
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {redact(str(k)): redact_structure(v, _depth=_depth + 1) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_structure(item, _depth=_depth + 1) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact(str(value))


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _require_int(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InputError(f"{key} must be a positive integer")
    return value


def _require_text(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip() or len(value) > 500:
        raise InputError(f"{key} must be nonempty text of at most 500 characters")
    return redact(value)


def _observations(redacted_log: str) -> list[dict[str, Any]]:
    lines = redacted_log.splitlines()
    found: list[dict[str, Any]] = []
    traceback_start: int | None = None
    for index, line in enumerate(lines, 1):
        if line.startswith("Traceback (most recent call last):"):
            traceback_start = index
            continue
        exception = re.match(r"^([A-Za-z_][\w.]*(?:Error|Exception|Failure))(?::\s*(.*))?$", line.strip())
        if exception and traceback_start is not None:
            message = redact(exception.group(2) or exception.group(1))[:500]
            found.append({"kind": "PYTHON_TRACEBACK", "error_class": exception.group(1),
                          "message": message, "line_start": traceback_start, "line_end": index})
            traceback_start = None
            continue
        pytest_failure = re.match(r"^FAILED\s+(\S+)(?:\s+-\s+(.+))?$", line.strip())
        if pytest_failure:
            message = redact(pytest_failure.group(2) or "test failed")[:500]
            found.append({"kind": "PYTEST_FAILURE", "error_class": "PYTEST_FAILURE",
                          "test_name": redact(pytest_failure.group(1))[:500],
                          "message": message, "line_start": index, "line_end": index})
    for item in found:
        # A fingerprint is a versioned matching attribute, never an entity ID.
        material = "|".join((PARSER_VERSION, item["kind"], item["error_class"],
                             item.get("test_name", ""), item["message"]))
        item["fingerprint"] = _digest(material)
    return found


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _connect(db_path: str | Path) -> sqlite3.Connection:
    if os.environ.get("TRACEROOT_DATABASE_URL"):
        raise InputError("The application supports SQLite only; PostgreSQL migrations are schema-only")
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS schema_meta (version INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS repository (
            id TEXT PRIMARY KEY,
            github_repo_id INTEGER NOT NULL UNIQUE,
            owner TEXT NOT NULL,
            name TEXT NOT NULL,
            installation_id TEXT,
            installation_status TEXT NOT NULL DEFAULT 'ACTIVE',
            retention_days INTEGER NOT NULL DEFAULT 90,
            model_opt_in INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS user_role (
            github_user_id INTEGER NOT NULL,
            repository_id TEXT NOT NULL,
            role TEXT NOT NULL,
            PRIMARY KEY (github_user_id, repository_id),
            FOREIGN KEY (repository_id) REFERENCES repository(id)
        );
        CREATE TABLE IF NOT EXISTS api_token (
            token_hash TEXT PRIMARY KEY,
            github_user_id INTEGER NOT NULL,
            expires_at INTEGER
        );
        CREATE TABLE IF NOT EXISTS run_attempt (
            repository_id INTEGER NOT NULL, github_run_id INTEGER NOT NULL,
            attempt_number INTEGER NOT NULL, conclusion TEXT NOT NULL,
            attempt_uuid TEXT, workflow_id INTEGER, event_type TEXT,
            branch TEXT, head_sha TEXT, completed_at_epoch INTEGER, created_at INTEGER,
            PRIMARY KEY (repository_id, github_run_id, attempt_number)
        );
        CREATE TABLE IF NOT EXISTS run_analysis (
            id TEXT PRIMARY KEY,
            repository_id INTEGER NOT NULL,
            github_run_id INTEGER NOT NULL,
            attempt_number INTEGER NOT NULL,
            revision INTEGER NOT NULL,
            stage TEXT NOT NULL,
            wait_reason TEXT,
            outcome TEXT,
            analysis_profile TEXT NOT NULL DEFAULT 'DETERMINISTIC',
            trigger_reason TEXT NOT NULL DEFAULT 'WEBHOOK',
            not_before INTEGER,
            deadline INTEGER,
            updated_at INTEGER NOT NULL,
            UNIQUE (repository_id, github_run_id, attempt_number, revision),
            FOREIGN KEY (repository_id, github_run_id, attempt_number)
              REFERENCES run_attempt(repository_id, github_run_id, attempt_number)
        );
        CREATE TABLE IF NOT EXISTS job_execution (
            id TEXT PRIMARY KEY, repository_id INTEGER NOT NULL,
            github_run_id INTEGER NOT NULL, attempt_number INTEGER NOT NULL,
            github_job_id INTEGER NOT NULL, name TEXT NOT NULL, conclusion TEXT NOT NULL,
            workflow_id INTEGER, event_type TEXT, branch TEXT,
            job_identity TEXT, matrix_signature TEXT, check_run_id INTEGER,
            checked_out_sha TEXT, checkout_status TEXT NOT NULL DEFAULT 'UNKNOWN',
            runner_name TEXT, completed_at_epoch INTEGER, environment_json TEXT,
            UNIQUE (repository_id, github_run_id, attempt_number, github_job_id),
            FOREIGN KEY (repository_id, github_run_id, attempt_number)
              REFERENCES run_attempt(repository_id, github_run_id, attempt_number)
        );
        CREATE TABLE IF NOT EXISTS evidence_version (
            id TEXT PRIMARY KEY, job_id TEXT NOT NULL,
            canonical_redacted_text TEXT NOT NULL, content_hash TEXT NOT NULL,
            redaction_version TEXT NOT NULL, parser_version TEXT NOT NULL,
            source_kind TEXT NOT NULL DEFAULT 'JOB_LOG',
            availability TEXT NOT NULL DEFAULT 'AVAILABLE',
            lineage_root TEXT, storage_key TEXT, created_at INTEGER,
            FOREIGN KEY (job_id) REFERENCES job_execution(id)
        );
        CREATE TABLE IF NOT EXISTS evidence_span (
            id TEXT PRIMARY KEY,
            evidence_id TEXT NOT NULL,
            line_start INTEGER NOT NULL,
            line_end INTEGER NOT NULL,
            content_hash TEXT NOT NULL,
            FOREIGN KEY (evidence_id) REFERENCES evidence_version(id)
        );
        CREATE TABLE IF NOT EXISTS observation (
            id TEXT PRIMARY KEY, evidence_id TEXT NOT NULL, job_id TEXT NOT NULL,
            kind TEXT NOT NULL, error_class TEXT NOT NULL, test_name TEXT,
            message TEXT NOT NULL, line_start INTEGER NOT NULL, line_end INTEGER NOT NULL,
            fingerprint TEXT NOT NULL,
            FOREIGN KEY (evidence_id) REFERENCES evidence_version(id),
            FOREIGN KEY (job_id) REFERENCES job_execution(id)
        );
        CREATE TABLE IF NOT EXISTS test_outcome (
            id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            evidence_id TEXT NOT NULL,
            test_identity TEXT NOT NULL,
            observed_status TEXT NOT NULL,
            retry_index INTEGER,
            observed_at INTEGER NOT NULL,
            parser_capabilities TEXT NOT NULL,
            completeness TEXT NOT NULL,
            FOREIGN KEY (job_id) REFERENCES job_execution(id),
            FOREIGN KEY (evidence_id) REFERENCES evidence_version(id)
        );
        CREATE TABLE IF NOT EXISTS test_coverage (
            job_id TEXT PRIMARY KEY,
            evidence_id TEXT NOT NULL,
            completeness TEXT NOT NULL,
            total_count INTEGER NOT NULL,
            passed_count INTEGER NOT NULL,
            failed_count INTEGER NOT NULL,
            skipped_count INTEGER NOT NULL,
            unknown_count INTEGER NOT NULL,
            FOREIGN KEY (job_id) REFERENCES job_execution(id),
            FOREIGN KEY (evidence_id) REFERENCES evidence_version(id)
        );
        CREATE TABLE IF NOT EXISTS job_submission (
            id TEXT PRIMARY KEY,
            idempotency_key TEXT UNIQUE NOT NULL,
            token_hash TEXT NOT NULL,
            repository_id INTEGER NOT NULL,
            github_run_id INTEGER NOT NULL,
            attempt_number INTEGER NOT NULL,
            check_run_id INTEGER NOT NULL,
            payload_kind TEXT NOT NULL,
            payload_digest TEXT NOT NULL,
            attribution TEXT NOT NULL,
            evidence_id TEXT,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS correlated_group (
            id TEXT PRIMARY KEY,
            repository_id INTEGER NOT NULL,
            github_run_id INTEGER NOT NULL,
            attempt_number INTEGER NOT NULL,
            job_id TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1,
            predecessor_group_id TEXT,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS baseline_decision (
            id TEXT PRIMARY KEY,
            repository_id INTEGER NOT NULL,
            failed_job_id INTEGER NOT NULL,
            algorithm_version TEXT NOT NULL,
            mechanism TEXT NOT NULL,
            status TEXT NOT NULL,
            selected_job_id INTEGER,
            decision_json TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS comparison_result (
            id TEXT PRIMARY KEY,
            baseline_decision_id TEXT NOT NULL,
            failed_job_id INTEGER NOT NULL,
            candidate_job_id INTEGER,
            algorithm_version TEXT NOT NULL,
            domains_json TEXT NOT NULL,
            confounds_json TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            FOREIGN KEY (baseline_decision_id) REFERENCES baseline_decision(id)
        );
        CREATE TABLE IF NOT EXISTS analysis_snapshot (
            id TEXT PRIMARY KEY, repository_id INTEGER NOT NULL, github_run_id INTEGER NOT NULL,
            attempt_number INTEGER NOT NULL, manifest_hash TEXT NOT NULL,
            manifest_json TEXT NOT NULL,
            UNIQUE (repository_id, github_run_id, attempt_number, manifest_hash),
            FOREIGN KEY (repository_id, github_run_id, attempt_number)
              REFERENCES run_attempt(repository_id, github_run_id, attempt_number)
        );
        CREATE TABLE IF NOT EXISTS diagnosis (
            id TEXT PRIMARY KEY, repository_id INTEGER NOT NULL, github_run_id INTEGER NOT NULL,
            attempt_number INTEGER NOT NULL, revision INTEGER NOT NULL,
            snapshot_id TEXT NOT NULL, snapshot_hash TEXT NOT NULL, report_json TEXT NOT NULL,
            UNIQUE (repository_id, github_run_id, attempt_number, revision),
            FOREIGN KEY (snapshot_id) REFERENCES analysis_snapshot(id),
            FOREIGN KEY (repository_id, github_run_id, attempt_number)
              REFERENCES run_attempt(repository_id, github_run_id, attempt_number)
        );
        CREATE TABLE IF NOT EXISTS claim (
            id TEXT PRIMARY KEY,
            snapshot_id TEXT NOT NULL,
            display_order INTEGER NOT NULL,
            claim_type TEXT NOT NULL,
            text TEXT NOT NULL,
            strength TEXT NOT NULL,
            evidence_links_json TEXT NOT NULL,
            limitations_json TEXT NOT NULL,
            FOREIGN KEY (snapshot_id) REFERENCES analysis_snapshot(id)
        );
        CREATE TABLE IF NOT EXISTS diagnosis_feedback (
            id TEXT PRIMARY KEY,
            diagnosis_id TEXT NOT NULL,
            github_user_id INTEGER NOT NULL,
            feedback_type TEXT NOT NULL,
            claim_id TEXT,
            comment TEXT NOT NULL,
            created_at INTEGER NOT NULL,
            FOREIGN KEY (diagnosis_id) REFERENCES diagnosis(id)
        );
        CREATE TABLE IF NOT EXISTS audit_event (
            id TEXT PRIMARY KEY,
            repository_id INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            actor TEXT NOT NULL,
            target_id TEXT NOT NULL,
            details_json TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS issue (
            id TEXT PRIMARY KEY,
            repository_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS issue_cluster_mapping (
            id TEXT PRIMARY KEY,
            issue_id TEXT NOT NULL,
            group_id TEXT NOT NULL,
            review_state TEXT NOT NULL,
            matching_rule_version TEXT NOT NULL,
            reviewed_by INTEGER,
            created_at INTEGER NOT NULL,
            FOREIGN KEY (issue_id) REFERENCES issue(id),
            FOREIGN KEY (group_id) REFERENCES correlated_group(id)
        );
        CREATE TABLE IF NOT EXISTS model_budget (
            repository_id INTEGER PRIMARY KEY,
            max_calls INTEGER NOT NULL DEFAULT 10,
            used_calls INTEGER NOT NULL DEFAULT 0,
            reserved_calls INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS model_invocation (
            id TEXT PRIMARY KEY,
            repository_id INTEGER NOT NULL,
            diagnosis_id TEXT,
            status TEXT NOT NULL,
            prompt_hash TEXT NOT NULL,
            response_json TEXT,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS analysis_operation (
            id TEXT PRIMARY KEY,
            idempotency_key TEXT UNIQUE NOT NULL,
            body_hash TEXT NOT NULL,
            repository_id INTEGER NOT NULL,
            github_run_id INTEGER NOT NULL,
            attempt_number INTEGER NOT NULL,
            analysis_id TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS webhook_delivery (
            delivery_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL,
            repository_id INTEGER NOT NULL, github_run_id INTEGER NOT NULL,
            attempt_number INTEGER NOT NULL, received_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS work_item (
            id TEXT PRIMARY KEY, repository_id INTEGER NOT NULL,
            github_run_id INTEGER NOT NULL, attempt_number INTEGER NOT NULL,
            owner TEXT NOT NULL, repo TEXT NOT NULL,
            status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
            not_before INTEGER NOT NULL, lease_until INTEGER,
            last_error TEXT,
            command_kind TEXT NOT NULL DEFAULT 'COLLECT_ATTEMPT',
            analysis_id TEXT,
            deadline INTEGER,
            UNIQUE(repository_id, github_run_id, attempt_number)
        );
        CREATE TABLE IF NOT EXISTS evidence_tombstone (
            evidence_id TEXT PRIMARY KEY, reason TEXT NOT NULL, deleted_at INTEGER NOT NULL,
            FOREIGN KEY (evidence_id) REFERENCES evidence_version(id)
        );
        CREATE TABLE IF NOT EXISTS snapshot_invalidation (
            snapshot_id TEXT NOT NULL, evidence_id TEXT NOT NULL, reason TEXT NOT NULL,
            invalidated_at INTEGER NOT NULL,
            PRIMARY KEY (snapshot_id, evidence_id),
            FOREIGN KEY (snapshot_id) REFERENCES analysis_snapshot(id),
            FOREIGN KEY (evidence_id) REFERENCES evidence_version(id)
        );
    """)
    version = conn.execute("SELECT version FROM schema_meta").fetchone()
    if version is None:
        conn.execute("INSERT INTO schema_meta(version) VALUES (?)", (SCHEMA_VERSION,))
        conn.commit()
    elif version[0] in (1, 2, 3):
        for col, defn in (("attempt_uuid", "TEXT"), ("workflow_id", "INTEGER"), ("event_type", "TEXT"),
                          ("branch", "TEXT"), ("head_sha", "TEXT"), ("completed_at_epoch", "INTEGER"),
                          ("created_at", "INTEGER")):
            _ensure_column(conn, "run_attempt", col, defn)
        for col, defn in (("workflow_id", "INTEGER"), ("event_type", "TEXT"), ("branch", "TEXT"),
                          ("job_identity", "TEXT"), ("matrix_signature", "TEXT"), ("check_run_id", "INTEGER"),
                          ("checked_out_sha", "TEXT"), ("checkout_status", "TEXT NOT NULL DEFAULT 'UNKNOWN'"),
                          ("runner_name", "TEXT"), ("completed_at_epoch", "INTEGER"), ("environment_json", "TEXT")):
            _ensure_column(conn, "job_execution", col, defn)
        for col, defn in (("source_kind", "TEXT NOT NULL DEFAULT 'JOB_LOG'"),
                          ("availability", "TEXT NOT NULL DEFAULT 'AVAILABLE'"),
                          ("lineage_root", "TEXT"), ("storage_key", "TEXT"), ("created_at", "INTEGER")):
            _ensure_column(conn, "evidence_version", col, defn)
        for col, defn in (("command_kind", "TEXT NOT NULL DEFAULT 'COLLECT_ATTEMPT'"),
                          ("analysis_id", "TEXT"), ("deadline", "INTEGER")):
            _ensure_column(conn, "work_item", col, defn)
        conn.execute("UPDATE schema_meta SET version=?", (SCHEMA_VERSION,))
        conn.commit()
    elif version[0] != SCHEMA_VERSION:
        conn.close()
        raise InputError("Unsupported database schema version")
    return conn


def record_audit_event(conn: sqlite3.Connection, repository_id: int, event_type: str,
                       actor: str, target_id: str, details: dict[str, Any] | None = None) -> str:
    import time

    event_id = str(uuid.uuid4())
    conn.execute(
        "INSERT INTO audit_event (id,repository_id,event_type,actor,target_id,details_json,created_at) VALUES (?,?,?,?,?,?,?)",
        (event_id, repository_id, event_type, actor, target_id,
         json.dumps(details or {}, sort_keys=True), int(time.time())),
    )
    return event_id


def register_repository(db_path: str | Path, github_repo_id: int, owner: str, name: str,
                        installation_id: str | None = None) -> dict[str, Any]:
    import time

    if not isinstance(github_repo_id, int) or isinstance(github_repo_id, bool) or github_repo_id <= 0:
        raise InputError("github_repo_id must be a positive integer")
    if not owner or not name:
        raise InputError("owner and name are required")
    with closing(_connect(db_path)) as conn, conn:
        existing = conn.execute("SELECT id, installation_status, retention_days, model_opt_in FROM repository WHERE github_repo_id=?",
                                (github_repo_id,)).fetchone()
        if existing:
            conn.execute("UPDATE repository SET owner=?, name=?, installation_id=COALESCE(?, installation_id) WHERE id=?",
                         (owner, name, installation_id, existing["id"]))
            return {"repository_uuid": existing["id"], "github_repo_id": github_repo_id,
                    "owner": owner, "name": name, "installation_status": existing["installation_status"]}
        repo_uuid = str(uuid.uuid4())
        conn.execute(
            "INSERT INTO repository (id,github_repo_id,owner,name,installation_id,created_at) VALUES (?,?,?,?,?,?)",
            (repo_uuid, github_repo_id, owner, name, installation_id, int(time.time())),
        )
        record_audit_event(conn, github_repo_id, "REPOSITORY_REGISTERED", "system", repo_uuid,
                           {"owner": owner, "name": name})
        return {"repository_uuid": repo_uuid, "github_repo_id": github_repo_id,
                "owner": owner, "name": name, "installation_status": "ACTIVE"}


def grant_user_role(db_path: str | Path, github_user_id: int, repository_uuid: str, role: str) -> None:
    if role not in {"READER", "MAINTAINER", "TENANT_ADMIN"}:
        raise InputError("Unsupported role")
    if not isinstance(github_user_id, int) or isinstance(github_user_id, bool) or github_user_id <= 0:
        raise InputError("github_user_id must be a positive integer")
    with closing(_connect(db_path)) as conn, conn:
        repo = conn.execute("SELECT github_repo_id FROM repository WHERE id=?", (repository_uuid,)).fetchone()
        if repo is None:
            raise InputError("Repository not found")
        conn.execute(
            "INSERT INTO user_role (github_user_id,repository_id,role) VALUES (?,?,?) "
            "ON CONFLICT(github_user_id,repository_id) DO UPDATE SET role=excluded.role",
            (github_user_id, repository_uuid, role),
        )
        record_audit_event(conn, repo["github_repo_id"], "ROLE_GRANTED", "admin",
                           str(github_user_id), {"role": role, "repository_uuid": repository_uuid})


def set_repository_policy(db_path: str | Path, repository_uuid: str, *,
                          retention_days: int | None = None,
                          model_opt_in: bool | None = None) -> dict[str, Any]:
    with closing(_connect(db_path)) as conn, conn:
        repo = conn.execute("SELECT * FROM repository WHERE id=?", (repository_uuid,)).fetchone()
        if repo is None:
            raise InputError("Repository not found")
        new_retention = repo["retention_days"] if retention_days is None else int(retention_days)
        if new_retention < 1 or new_retention > 3650:
            raise InputError("retention_days must be between 1 and 3650")
        new_opt_in = repo["model_opt_in"] if model_opt_in is None else (1 if model_opt_in else 0)
        conn.execute("UPDATE repository SET retention_days=?, model_opt_in=? WHERE id=?",
                     (new_retention, new_opt_in, repository_uuid))
        record_audit_event(conn, repo["github_repo_id"], "POLICY_UPDATED", "admin", repository_uuid,
                           {"retention_days": new_retention, "model_opt_in": bool(new_opt_in)})
        return {"repository_uuid": repository_uuid, "retention_days": new_retention,
                "model_opt_in": bool(new_opt_in)}


def ingest_fixture(db_path: str | Path, fixture: dict[str, Any], *,
                   authenticated_source: bool = False) -> dict[str, Any]:
    """Ingest one completed attempt atomically; replay is idempotent.

    The fixture is an explicitly local test input, not authenticated GitHub data.
    """
    import time

    if not isinstance(fixture, dict):
        raise InputError("Fixture must be a JSON object")
    repository_id = _require_int(fixture, "repository_id")
    run_id = _require_int(fixture, "github_run_id")
    attempt = _require_int(fixture, "attempt_number")
    conclusion = _require_text(fixture, "conclusion")
    jobs = fixture.get("jobs")
    if not isinstance(jobs, list) or not jobs:
        raise InputError("jobs must be a nonempty list")
    now = int(time.time())
    workflow_id = fixture.get("workflow_id") if isinstance(fixture.get("workflow_id"), int) else None
    event_type = redact(fixture["event_type"])[:100] if isinstance(fixture.get("event_type"), str) else None
    branch = redact(fixture["branch"])[:200] if isinstance(fixture.get("branch"), str) else None
    head_sha = redact(fixture["head_sha"])[:64] if isinstance(fixture.get("head_sha"), str) else None
    completed_at_epoch = fixture.get("completed_at_epoch") if isinstance(fixture.get("completed_at_epoch"), int) else now
    prepared = []
    seen_ids: set[int] = set()
    for raw_job in jobs:
        if not isinstance(raw_job, dict):
            raise InputError("Each job must be an object")
        github_job_id = _require_int(raw_job, "github_job_id")
        if github_job_id in seen_ids:
            raise InputError("Duplicate job ID in fixture")
        seen_ids.add(github_job_id)
        name = _require_text(raw_job, "name")
        job_conclusion = _require_text(raw_job, "conclusion")
        raw_log = raw_job.get("log")
        if not isinstance(raw_log, str):
            raise InputError("Job log must be text")
        canonical = redact(raw_log)
        job_meta = {
            "workflow_id": raw_job.get("workflow_id") if isinstance(raw_job.get("workflow_id"), int) else workflow_id,
            "event_type": redact(raw_job["event_type"])[:100] if isinstance(raw_job.get("event_type"), str) else event_type,
            "branch": redact(raw_job["branch"])[:200] if isinstance(raw_job.get("branch"), str) else branch,
            "job_identity": redact(raw_job["job_identity"])[:200] if isinstance(raw_job.get("job_identity"), str) else name,
            "matrix_signature": redact(raw_job["matrix_signature"])[:200] if isinstance(raw_job.get("matrix_signature"), str) else "",
            "check_run_id": raw_job.get("check_run_id") if isinstance(raw_job.get("check_run_id"), int) else None,
            "checked_out_sha": redact(raw_job["checked_out_sha"])[:64] if isinstance(raw_job.get("checked_out_sha"), str) else head_sha,
            "checkout_status": raw_job.get("checkout_status") if raw_job.get("checkout_status") in {
                "INSTRUMENTED_CHECKOUT", "JOB_REPORTED", "EVENT_SHA_ONLY", "UNKNOWN"} else (
                "EVENT_SHA_ONLY" if head_sha else "UNKNOWN"),
            "runner_name": redact(raw_job["runner_name"])[:200] if isinstance(raw_job.get("runner_name"), str) else None,
            "completed_at_epoch": raw_job.get("completed_at_epoch") if isinstance(raw_job.get("completed_at_epoch"), int) else completed_at_epoch,
            "environment_json": json.dumps(redact_structure(raw_job["environment"]), sort_keys=True) if isinstance(raw_job.get("environment"), dict) else None,
        }
        prepared.append((github_job_id, name, job_conclusion, canonical, _digest(canonical),
                         _observations(canonical), job_meta))
    with closing(_connect(db_path)) as conn:
        with conn:
            existing_run = conn.execute("""SELECT conclusion FROM run_attempt WHERE
                repository_id=? AND github_run_id=? AND attempt_number=?""",
                (repository_id, run_id, attempt)).fetchone()
            if existing_run and existing_run[0] != conclusion:
                raise ConflictError("Attempt metadata changed; create an analysis revision")
            conn.execute("""INSERT OR IGNORE INTO run_attempt
                (repository_id, github_run_id, attempt_number, conclusion, attempt_uuid,
                 workflow_id, event_type, branch, head_sha, completed_at_epoch, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (repository_id, run_id, attempt, conclusion, str(uuid.uuid4()),
                 workflow_id, event_type, branch, head_sha, completed_at_epoch, now))
            for github_job_id, name, job_conclusion, canonical, content_hash, observations, job_meta in prepared:
                existing = conn.execute("""SELECT j.id, j.name, j.conclusion, e.content_hash
                    FROM job_execution j JOIN evidence_version e ON e.job_id=j.id
                    WHERE j.repository_id=? AND j.github_run_id=? AND j.attempt_number=?
                    AND j.github_job_id=? ORDER BY e.created_at ASC LIMIT 1""",
                    (repository_id, run_id, attempt, github_job_id)).fetchone()
                if existing:
                    if (existing[1], existing[2], existing[3]) != (name, job_conclusion, content_hash):
                        raise ConflictError("Existing job evidence differs; immutable attempt preserved")
                    continue
                job_id, evidence_id = str(uuid.uuid4()), str(uuid.uuid4())
                conn.execute("""INSERT INTO job_execution
                    (id, repository_id, github_run_id, attempt_number, github_job_id, name, conclusion,
                     workflow_id, event_type, branch, job_identity, matrix_signature, check_run_id,
                     checked_out_sha, checkout_status, runner_name, completed_at_epoch, environment_json)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (job_id, repository_id, run_id, attempt, github_job_id, name, job_conclusion,
                     job_meta["workflow_id"], job_meta["event_type"], job_meta["branch"],
                     job_meta["job_identity"], job_meta["matrix_signature"], job_meta["check_run_id"],
                     job_meta["checked_out_sha"], job_meta["checkout_status"], job_meta["runner_name"],
                     job_meta["completed_at_epoch"], job_meta["environment_json"]))
                conn.execute("""INSERT INTO evidence_version
                    (id, job_id, canonical_redacted_text, content_hash, redaction_version, parser_version,
                     source_kind, availability, lineage_root, created_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (evidence_id, job_id, canonical, content_hash, REDACTION_VERSION, PARSER_VERSION,
                     "GITHUB_JOB_LOG" if authenticated_source else "LOCAL_FIXTURE", "AVAILABLE",
                     evidence_id, now))
                seen_fps: set[str] = set()
                for item in observations:
                    obs_id = str(uuid.uuid4())
                    span_id = str(uuid.uuid4())
                    conn.execute("INSERT INTO evidence_span VALUES (?,?,?,?,?)",
                                 (span_id, evidence_id, item["line_start"], item["line_end"], content_hash))
                    conn.execute("""INSERT INTO observation VALUES (?,?,?,?,?,?,?,?,?,?)""",
                                 (obs_id, evidence_id, job_id, item["kind"],
                                  item["error_class"], item.get("test_name"), item["message"],
                                  item["line_start"], item["line_end"], item["fingerprint"]))
                    if item["fingerprint"] not in seen_fps:
                        seen_fps.add(item["fingerprint"])
                        conn.execute("""INSERT INTO correlated_group
                            (id, repository_id, github_run_id, attempt_number, job_id, fingerprint, revision, created_at)
                            VALUES (?,?,?,?,?,?,1,?)""",
                            (str(uuid.uuid4()), repository_id, run_id, attempt, job_id, item["fingerprint"], now))
            source_type = "GITHUB_API" if authenticated_source else "LOCAL_FIXTURE"
            report = _build_report(conn, repository_id, run_id, attempt, source_type)
            manifest = report.pop("_input_manifest")
            existing_report = conn.execute("""SELECT snapshot_hash, report_json FROM diagnosis
                WHERE repository_id=? AND github_run_id=? AND attempt_number=? AND revision=1""",
                (repository_id, run_id, attempt)).fetchone()
            if existing_report:
                if existing_report[0] != report["snapshot_hash"]:
                    raise ConflictError("Published report inputs changed; revision required")
                return json.loads(existing_report[1])
            snapshot_id = str(uuid.uuid4())
            conn.execute("INSERT INTO analysis_snapshot VALUES (?,?,?,?,?,?)",
                         (snapshot_id, repository_id, run_id, attempt, report["snapshot_hash"],
                          json.dumps(manifest, sort_keys=True)))
            report["analysis_snapshot_id"] = snapshot_id
            conn.execute("INSERT INTO diagnosis VALUES (?,?,?,?,?,?,?,?)",
                         (report["diagnosis_id"], repository_id, run_id, attempt, 1,
                          snapshot_id, report["snapshot_hash"], json.dumps(report, sort_keys=True)))
            conn.execute("""INSERT OR IGNORE INTO run_analysis
                (id, repository_id, github_run_id, attempt_number, revision, stage, wait_reason, outcome, updated_at)
                VALUES (?,?,?,?,1,'PUBLISHED',NULL,?,?)""",
                (str(uuid.uuid4()), repository_id, run_id, attempt,
                 "INCONCLUSIVE" if report["disposition"] == "INCONCLUSIVE" else "COMPLETE", now))
            record_audit_event(conn, repository_id, "DIAGNOSIS_PUBLISHED", source_type,
                               report["diagnosis_id"], {"snapshot_id": snapshot_id, "revision": 1})
            return report


def _build_report(conn: sqlite3.Connection, repository_id: int, run_id: int,
                  attempt: int, source_type: str) -> dict[str, Any]:
    rows = conn.execute("""SELECT j.github_job_id, j.name, j.conclusion,
        e.id AS evidence_id, e.content_hash, o.id AS observation_id, o.kind,
        o.error_class, o.test_name, o.message, o.line_start, o.line_end, o.fingerprint
        FROM job_execution j JOIN evidence_version e ON e.job_id=j.id
        LEFT JOIN observation o ON o.job_id=j.id
        WHERE j.repository_id=? AND j.github_run_id=? AND j.attempt_number=?
        ORDER BY j.github_job_id, o.line_start, o.id""", (repository_id, run_id, attempt)).fetchall()
    manifest = {"parser_version": PARSER_VERSION, "redaction_version": REDACTION_VERSION,
                "source_type": source_type,
                "jobs": sorted({(row["github_job_id"], row["name"], row["conclusion"],
                                 row["evidence_id"], row["content_hash"]) for row in rows}),
                "observations": sorted({(row["observation_id"], row["fingerprint"],
                                          row["line_start"], row["line_end"])
                                         for row in rows if row["observation_id"]})}
    snapshot_hash = _digest(json.dumps(manifest, sort_keys=True, separators=(",", ":")))
    groups: dict[tuple[int, str], dict[str, Any]] = {}
    for row in rows:
        if row["observation_id"] is None:
            continue
        key = (row["github_job_id"], row["fingerprint"])
        group = groups.setdefault(key, {"job_id": row["github_job_id"], "job_name": row["name"],
                                       "fingerprint": row["fingerprint"], "observations": []})
        group["observations"].append({"observation_id": row["observation_id"], "kind": row["kind"],
            "error_class": row["error_class"], "test_name": row["test_name"], "message": row["message"],
            "citation": {"evidence_version_id": row["evidence_id"], "content_hash": row["content_hash"],
                         "line_start": row["line_start"], "line_end": row["line_end"]}})
    job_summaries = []
    seen: set[int] = set()
    for row in rows:
        if row["github_job_id"] not in seen:
            seen.add(row["github_job_id"])
            job_summaries.append({"github_job_id": row["github_job_id"], "name": row["name"],
                                  "conclusion": row["conclusion"]})
    return {"diagnosis_id": str(uuid.uuid4()), "repository_id": repository_id,
            "github_run_id": run_id, "attempt_number": attempt, "revision": 1,
            "snapshot_hash": snapshot_hash, "parser_version": PARSER_VERSION,
            "redaction_version": REDACTION_VERSION, "source_type": source_type,
            "disposition": "INCONCLUSIVE",
            "jobs": job_summaries, "groups": list(groups.values()),
            "_input_manifest": manifest,
            "limitations": (["Fixture input is not authenticated GitHub data."]
                            if source_type == "LOCAL_FIXTURE" else
                            ["GitHub API collection does not verify the code actually checked out by a job."])
            + ["No baseline or causal verification was performed."]}


def get_report(db_path: str | Path, repository_id: int, run_id: int, attempt: int) -> dict[str, Any]:
    with closing(_connect(db_path)) as conn:
        row = conn.execute("""SELECT report_json FROM diagnosis WHERE repository_id=?
            AND github_run_id=? AND attempt_number=? ORDER BY revision DESC LIMIT 1""",
            (repository_id, run_id, attempt)).fetchone()
        if row is None:
            raise InputError("Report not found")
        report = json.loads(row[0])
        invalidated = conn.execute("""SELECT evidence_id FROM snapshot_invalidation
            WHERE snapshot_id=? ORDER BY evidence_id""", (report["analysis_snapshot_id"],)).fetchall()
        if invalidated:
            report["invalidated_evidence_ids"] = [item[0] for item in invalidated]
            warning = "One or more cited evidence versions were deleted; affected claims need re-evaluation."
            if warning not in report["limitations"]:
                report["limitations"].append(warning)
        return report


def get_cited_lines(db_path: str | Path, evidence_id: str, content_hash: str,
                    line_start: int, line_end: int) -> str:
    with closing(_connect(db_path)) as conn:
        row = conn.execute("SELECT canonical_redacted_text, content_hash FROM evidence_version WHERE id=?",
                           (evidence_id,)).fetchone()
        deleted = conn.execute("SELECT 1 FROM evidence_tombstone WHERE evidence_id=?",
                               (evidence_id,)).fetchone()
        if deleted:
            raise InputError("Evidence deleted")
        if row is None or row[1] != content_hash:
            raise InputError("Evidence version unavailable")
        lines = row[0].splitlines()
        if line_start < 1 or line_end < line_start or line_end > len(lines):
            raise InputError("Citation span invalid")
        return "\n".join(lines[line_start - 1:line_end])


def delete_evidence(db_path: str | Path, evidence_id: str, reason: str = "RETENTION") -> int:
    """Remove canonical content, purge derivatives, and append invalidation events; return affected snapshots."""
    import time

    if reason not in {"RETENTION", "PRIVACY_REQUEST", "SECRET_EXPOSURE"}:
        raise InputError("Unsupported deletion reason")
    now = int(time.time())
    with closing(_connect(db_path)) as conn:
        with conn:
            row = conn.execute(
                "SELECT e.id, j.repository_id FROM evidence_version e JOIN job_execution j ON j.id=e.job_id WHERE e.id=?",
                (evidence_id,),
            ).fetchone()
            if row is None:
                raise InputError("Evidence not found")
            if conn.execute("SELECT 1 FROM evidence_tombstone WHERE evidence_id=?",
                            (evidence_id,)).fetchone():
                return 0
            # Derived observation, span, and test-outcome text may itself contain diagnostic content.
            conn.execute("UPDATE observation SET message='[DELETED]', test_name=NULL WHERE evidence_id=?",
                         (evidence_id,))
            conn.execute("DELETE FROM evidence_span WHERE evidence_id=?", (evidence_id,))
            conn.execute("DELETE FROM test_outcome WHERE evidence_id=?", (evidence_id,))
            conn.execute("DELETE FROM test_coverage WHERE evidence_id=?", (evidence_id,))
            conn.execute("UPDATE evidence_version SET canonical_redacted_text='', availability='DELETED' WHERE id=?",
                         (evidence_id,))
            conn.execute("INSERT INTO evidence_tombstone VALUES (?,?,?)",
                         (evidence_id, reason, now))
            record_audit_event(conn, row["repository_id"], "EVIDENCE_DELETED", "system",
                               evidence_id, {"reason": reason})
            affected = 0
            for snapshot in conn.execute("SELECT id,manifest_json FROM analysis_snapshot"):
                manifest = json.loads(snapshot["manifest_json"])
                if any(job[3] == evidence_id for job in manifest.get("jobs", [])):
                    conn.execute("INSERT OR IGNORE INTO snapshot_invalidation VALUES (?,?,?,?)",
                                 (snapshot["id"], evidence_id, reason, now))
                    affected += 1
                    for diagnosis in conn.execute("SELECT id,report_json FROM diagnosis WHERE snapshot_id=?",
                                                  (snapshot["id"],)):
                        report = json.loads(diagnosis["report_json"])
                        for group in report.get("groups", []):
                            for observation in group.get("observations", []):
                                if observation.get("citation", {}).get("evidence_version_id") == evidence_id:
                                    observation["message"] = "[DELETED]"
                                    observation["test_name"] = None
                        for claim in report.get("claims", []):
                            for link in claim.get("evidence_links", []):
                                if link.get("evidence_version_id") == evidence_id:
                                    link["availability"] = "DELETED"
                        ids = set(report.get("invalidated_evidence_ids", []))
                        ids.add(evidence_id)
                        report["invalidated_evidence_ids"] = sorted(ids)
                        warning = "One or more cited evidence versions were deleted; affected claims need re-evaluation."
                        if warning not in report["limitations"]:
                            report["limitations"].append(warning)
                        conn.execute("UPDATE diagnosis SET report_json=? WHERE id=?",
                                     (json.dumps(report, sort_keys=True), diagnosis["id"]))
            return affected


def markdown_report(report: dict[str, Any]) -> str:
    def escape(text: object) -> str:
        value = str(text).replace("<", "&lt;").replace(">", "&gt;")
        return re.sub(r"([\\`*_{}\[\]()#+|])", r"\\\1", value)

    lines = [f"# TraceRoot report: run {report['github_run_id']} attempt {report['attempt_number']}", "",
             f"Disposition: **{escape(report['disposition'])}**", "", "## Jobs", ""]
    for job in report["jobs"]:
        lines.append(f"- {escape(job['name'])}: {escape(job['conclusion'])} (job {job['github_job_id']})")
    lines.extend(["", "## Observed failures", ""])
    if not report["groups"]:
        lines.append("No supported Python or pytest failure pattern was found in the supplied logs.")
    current_job: int | None = None
    for group in report["groups"]:
        if group["job_id"] != current_job:
            current_job = group["job_id"]
            lines.append(f"### {escape(group['job_name'])}")
        for observation in group["observations"]:
            citation = observation["citation"]
            lines.append(f"- {escape(observation['error_class'])}: {escape(observation['message'])} "
                         f"(evidence {citation['evidence_version_id']}, lines "
                         f"{citation['line_start']}-{citation['line_end']})")
    if report.get("baseline_decision"):
        bd = report["baseline_decision"]
        lines.extend(["", "## Baseline comparison", "",
                      f"- Status: {escape(bd.get('status'))}"
                      + (f" (selected job {bd.get('selected_job_id')})" if bd.get("selected_job_id") else "")])
    if report.get("claims"):
        lines.extend(["", "## Claims", ""])
        for claim in report["claims"]:
            lines.append(f"- [{escape(claim.get('claim_type'))} / {escape(claim.get('strength'))}] "
                         f"{escape(claim.get('text'))}")
    lines.extend(["", "## Limits", ""])
    lines.extend(f"- {escape(limit)}" for limit in report["limitations"])
    return "\n".join(lines) + "\n"
