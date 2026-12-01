"""RunAnalysis state machine, analysis revisions, and group lineage transitions."""

from __future__ import annotations

import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from .core import ConflictError, InputError, _connect, record_audit_event


STAGES = (
    "CREATED",
    "COLLECTING",
    "PARSING",
    "GROUPING",
    "COMPARING",
    "VERIFYING",
    "PUBLISHING",
    "PUBLISHED",
)
WAIT_REASONS = (None, "GITHUB_RATE_LIMIT", "EVIDENCE_FETCH", "BASELINE_EVIDENCE", "MODEL_BUDGET")
OUTCOMES = (None, "COMPLETE", "PARTIAL", "INCONCLUSIVE", "FAILED", "CANCELLED")


def transition_analysis(db_path: str | Path, analysis_id: str, *,
                        next_stage: str | None = None,
                        wait_reason: str | None = ...,  # type: ignore[assignment]
                        outcome: str | None = ...,  # type: ignore[assignment]
                        not_before: int | None = None) -> dict[str, Any]:
    """Enforce forward-only stage progression and orthogonal wait/outcome updates."""
    now = int(time.time())
    with closing(_connect(db_path)) as conn, conn:
        row = conn.execute("SELECT * FROM run_analysis WHERE id=?", (analysis_id,)).fetchone()
        if row is None:
            raise InputError("RunAnalysis not found")
        if row["stage"] == "PUBLISHED" or row["outcome"] == "CANCELLED":
            raise ConflictError("Terminal RunAnalysis cannot transition; create a new revision")

        target_stage = row["stage"] if next_stage is None else next_stage
        if target_stage not in STAGES:
            raise InputError("Invalid pipeline stage")
        if STAGES.index(target_stage) < STAGES.index(row["stage"]):
            raise ConflictError(f"Backward stage transition {row['stage']} -> {target_stage} forbidden")

        target_wait = row["wait_reason"] if wait_reason is ... else wait_reason
        if target_wait not in WAIT_REASONS:
            raise InputError("Invalid wait_reason")

        target_outcome = row["outcome"] if outcome is ... else outcome
        if target_outcome not in OUTCOMES:
            raise InputError("Invalid outcome")
        if target_stage == "PUBLISHED" and target_outcome is None:
            target_outcome = "COMPLETE"

        conn.execute("""UPDATE run_analysis
            SET stage=?, wait_reason=?, outcome=?, not_before=?, updated_at=?
            WHERE id=?""",
            (target_stage, target_wait, target_outcome, not_before, now, analysis_id))
        return {"analysis_id": analysis_id, "revision": row["revision"],
                "stage": target_stage, "wait_reason": target_wait,
                "outcome": target_outcome, "updated_at": now}


def create_analysis_revision(db_path: str | Path, repository_id: int, run_id: int,
                             attempt: int, *, trigger_reason: str = "MANUAL_REQUEST",
                             analysis_profile: str = "DETERMINISTIC") -> dict[str, Any]:
    """Create a new RunAnalysis revision without mutating earlier published revisions."""
    now = int(time.time())
    with closing(_connect(db_path)) as conn, conn:
        attempt_row = conn.execute("""SELECT 1 FROM run_attempt
            WHERE repository_id=? AND github_run_id=? AND attempt_number=?""",
            (repository_id, run_id, attempt)).fetchone()
        if attempt_row is None:
            raise InputError("RunAttempt not found")
        latest = conn.execute("""SELECT COALESCE(MAX(revision), 0) FROM run_analysis
            WHERE repository_id=? AND github_run_id=? AND attempt_number=?""",
            (repository_id, run_id, attempt)).fetchone()[0]
        new_rev = latest + 1
        analysis_id = str(uuid.uuid4())
        conn.execute("""INSERT INTO run_analysis
            (id, repository_id, github_run_id, attempt_number, revision, stage, wait_reason,
             outcome, analysis_profile, trigger_reason, updated_at)
            VALUES (?,?,?,?,?,'CREATED',NULL,NULL,?,?,?)""",
            (analysis_id, repository_id, run_id, attempt, new_rev,
             analysis_profile, trigger_reason, now))
        record_audit_event(conn, repository_id, "ANALYSIS_REVISION_CREATED", trigger_reason,
                           analysis_id, {"run_id": run_id, "attempt": attempt, "revision": new_rev})
        return {"analysis_id": analysis_id, "revision": new_rev, "stage": "CREATED"}


def create_analysis_operation_atomic(db_path: str | Path, attempt_uuid: str,
                                     idempotency_key: str, body_hash: str,
                                     user_id: int, *,
                                     trigger_reason: str = "MANUAL_REQUEST",
                                     analysis_profile: str = "DETERMINISTIC") -> tuple[int, dict[str, Any]]:
    """Atomically authorize, reserve idempotency key, and create RunAnalysis + operation."""
    now = int(time.time())
    with closing(_connect(db_path)) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            att = conn.execute("SELECT * FROM run_attempt WHERE attempt_uuid=?", (attempt_uuid,)).fetchone()
            if att is None:
                raise InputError("RESOURCE_NOT_FOUND")
            role_row = conn.execute("""SELECT u.role FROM user_role u
                JOIN repository r ON r.id=u.repository_id
                WHERE u.github_user_id=? AND r.github_repo_id=?
                AND r.installation_status='ACTIVE'""",
                (user_id, att["repository_id"])).fetchone()
            if role_row is None:
                raise InputError("RESOURCE_NOT_FOUND")
            if role_row["role"] not in {"MAINTAINER", "TENANT_ADMIN"}:
                raise PermissionError("FORBIDDEN")

            prior = conn.execute("SELECT * FROM analysis_operation WHERE idempotency_key=?",
                                 (idempotency_key,)).fetchone()
            if prior is not None:
                if (prior["body_hash"] != body_hash or
                        (prior["repository_id"], prior["github_run_id"], prior["attempt_number"]) !=
                        (att["repository_id"], att["github_run_id"], att["attempt_number"])):
                    raise ConflictError("Idempotency-Key reused with different body")
                conn.commit()
                return 200, {"operation_id": prior["id"], "analysis_id": prior["analysis_id"],
                             "status_url": f"/api/v1/attempts/{attempt_uuid}"}

            latest = conn.execute("""SELECT COALESCE(MAX(revision), 0) FROM run_analysis
                WHERE repository_id=? AND github_run_id=? AND attempt_number=?""",
                (att["repository_id"], att["github_run_id"], att["attempt_number"])).fetchone()[0]
            new_rev = latest + 1
            analysis_id = str(uuid.uuid4())
            op_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO run_analysis
                (id, repository_id, github_run_id, attempt_number, revision, stage, wait_reason,
                 outcome, analysis_profile, trigger_reason, updated_at)
                VALUES (?,?,?,?,?,'CREATED',NULL,NULL,?,?,?)""",
                (analysis_id, att["repository_id"], att["github_run_id"], att["attempt_number"],
                 new_rev, analysis_profile, trigger_reason, now))
            conn.execute("""INSERT INTO analysis_operation VALUES (?,?,?,?,?,?,?,?)""",
                         (op_id, idempotency_key, body_hash, att["repository_id"],
                          att["github_run_id"], att["attempt_number"], analysis_id, now))
            record_audit_event(conn, att["repository_id"], "ANALYSIS_REVISION_CREATED",
                               str(user_id), analysis_id,
                               {"run_id": att["github_run_id"], "attempt": att["attempt_number"], "revision": new_rev})
            conn.commit()
            return 202, {"operation_id": op_id, "analysis_id": analysis_id,
                         "status_url": f"/api/v1/attempts/{attempt_uuid}"}
        except Exception:
            conn.rollback()
            raise


def split_group(db_path: str | Path, group_id: str, new_fingerprints: list[str]) -> list[dict[str, Any]]:
    """Split a CorrelatedGroup into successor groups without mutating published history."""
    if len(new_fingerprints) < 2:
        raise InputError("Splitting a group requires at least two target fingerprints")
    now = int(time.time())
    with closing(_connect(db_path)) as conn, conn:
        parent = conn.execute("SELECT * FROM correlated_group WHERE id=?", (group_id,)).fetchone()
        if parent is None:
            raise InputError("CorrelatedGroup not found")
        successors: list[dict[str, Any]] = []
        for fp in new_fingerprints:
            succ_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO correlated_group
                (id, repository_id, github_run_id, attempt_number, job_id, fingerprint,
                 revision, predecessor_group_id, created_at)
                VALUES (?,?,?,?,?,?,?,?,?)""",
                (succ_id, parent["repository_id"], parent["github_run_id"],
                 parent["attempt_number"], parent["job_id"], fp,
                 parent["revision"] + 1, group_id, now))
            successors.append({"group_id": succ_id, "fingerprint": fp,
                               "revision": parent["revision"] + 1, "predecessor_group_id": group_id})
        # Mark any existing confirmed/candidate issue mappings on parent as CANDIDATE on successors
        mappings = conn.execute("SELECT issue_id, matching_rule_version FROM issue_cluster_mapping WHERE group_id=?",
                                (group_id,)).fetchall()
        for m in mappings:
            for succ in successors:
                conn.execute("""INSERT INTO issue_cluster_mapping
                    (id, issue_id, group_id, review_state, matching_rule_version, created_at)
                    VALUES (?,?,?,'CANDIDATE',?,?)""",
                    (str(uuid.uuid4()), m["issue_id"], succ["group_id"], m["matching_rule_version"], now))
        record_audit_event(conn, parent["repository_id"], "GROUP_SPLIT", "system", group_id,
                           {"successors": [s["group_id"] for s in successors]})
        return successors
