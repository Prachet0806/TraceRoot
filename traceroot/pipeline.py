"""On-demand re-analysis of a stored attempt."""

from __future__ import annotations

import json
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from .core import ConflictError, InputError, _connect, record_audit_event
from .diagnosis import publish_revision


def create_analysis_operation_atomic(db_path: str | Path, attempt_uuid: str,
                                     idempotency_key: str, body_hash: str,
                                     user_id: int, *,
                                     trigger_reason: str = "MANUAL_REQUEST",
                                     analysis_profile: str = "DETERMINISTIC") -> tuple[int, dict[str, Any]]:
    """Atomically authorize, reserve the idempotency key, and publish a new diagnosis revision."""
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
            manifest = conn.execute("""SELECT s.manifest_json FROM diagnosis d
                JOIN analysis_snapshot s ON s.id=d.snapshot_id
                WHERE d.repository_id=? AND d.github_run_id=? AND d.attempt_number=?
                ORDER BY d.revision DESC LIMIT 1""",
                (att["repository_id"], att["github_run_id"], att["attempt_number"])).fetchone()
            if manifest is None:
                raise InputError("RESOURCE_NOT_FOUND")
            report = publish_revision(
                conn, att["repository_id"], att["github_run_id"], att["attempt_number"],
                baseline_decision_id=json.loads(manifest["manifest_json"]).get("baseline_decision_id"))
            analysis_id = str(uuid.uuid4())
            op_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO run_analysis
                (id, repository_id, github_run_id, attempt_number, revision, stage, wait_reason,
                 outcome, analysis_profile, trigger_reason, updated_at)
                VALUES (?,?,?,?,?,'PUBLISHED',NULL,?,?,?,?)""",
                (analysis_id, att["repository_id"], att["github_run_id"], att["attempt_number"],
                 new_rev, "INCONCLUSIVE" if report["disposition"] == "INCONCLUSIVE" else "COMPLETE",
                 analysis_profile, trigger_reason, now))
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
