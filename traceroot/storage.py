"""SQLite schema, connection, audit events and repository administration."""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from .errors import InputError


SCHEMA_VERSION = 5
def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _connect(db_path: str | Path) -> sqlite3.Connection:
    if os.environ.get("TRACEROOT_DATABASE_URL"):
        raise InputError("The application supports SQLite only; unset TRACEROOT_DATABASE_URL")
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
            lineage_root TEXT, storage_key TEXT, created_at INTEGER, availability_reason TEXT,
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
        CREATE TABLE IF NOT EXISTS pending_job_evidence (
            submission_id TEXT PRIMARY KEY,
            payload_json TEXT NOT NULL,
            FOREIGN KEY (submission_id) REFERENCES job_submission(id)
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
        CREATE TABLE IF NOT EXISTS comparison_citation (
            comparison_id TEXT NOT NULL,
            side TEXT NOT NULL,
            link_json TEXT NOT NULL,
            PRIMARY KEY (comparison_id, side),
            FOREIGN KEY (comparison_id) REFERENCES comparison_result(id)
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
    elif version[0] in (1, 2, 3, 4):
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
                          ("lineage_root", "TEXT"), ("storage_key", "TEXT"), ("created_at", "INTEGER"),
                          ("availability_reason", "TEXT")):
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
                        installation_id: str | None = None, *, reactivate: bool = False) -> dict[str, Any]:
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
            status = existing["installation_status"]
            if reactivate and status != "ACTIVE":
                status = "ACTIVE"
                conn.execute("UPDATE repository SET installation_status='ACTIVE' WHERE id=?", (existing["id"],))
                conn.execute("""UPDATE work_item SET status='PENDING', attempts=0, not_before=?, last_error=NULL
                    WHERE repository_id=? AND status='FAILED' AND last_error='INSTALLATION_REVOKED'""",
                             (int(time.time()), github_repo_id))
                record_audit_event(conn, github_repo_id, "REPOSITORY_REACTIVATED", "admin", existing["id"], {})
            return {"repository_uuid": existing["id"], "github_repo_id": github_repo_id,
                    "owner": owner, "name": name, "installation_status": status}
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
