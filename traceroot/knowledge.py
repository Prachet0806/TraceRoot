"""Issue recurrence tracking and bounded, opt-in model gateway."""

from __future__ import annotations

import json
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from .core import ConflictError, InputError, _connect, _digest, record_audit_event, redact


ALLOWED_MODEL_TOOLS = frozenset({"get_redacted_observation", "get_baseline_summary", "get_cited_lines"})


def create_issue(db_path: str | Path, repository_id: int, title: str,
                 group_id: str | None = None,
                 matching_rule_version: str = "fp-1") -> dict[str, Any]:
    """Create a repository-scoped Issue and optional CANDIDATE group mapping."""
    now = int(time.time())
    clean_title = redact(title).strip()[:300]
    if not clean_title:
        raise InputError("Issue title is required")
    issue_id = str(uuid.uuid4())
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("INSERT INTO issue VALUES (?,?,?,?,?)",
                     (issue_id, repository_id, clean_title, "OPEN", now))
        mapping_id = None
        if group_id is not None:
            grp = conn.execute("SELECT repository_id FROM correlated_group WHERE id=?",
                               (group_id,)).fetchone()
            if grp is None or grp["repository_id"] != repository_id:
                raise InputError("CorrelatedGroup not found in repository")
            mapping_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO issue_cluster_mapping
                (id, issue_id, group_id, review_state, matching_rule_version, created_at)
                VALUES (?,?,?,'CANDIDATE',?,?)""",
                (mapping_id, issue_id, group_id, matching_rule_version, now))
        record_audit_event(conn, repository_id, "ISSUE_CREATED", "maintainer", issue_id,
                           {"group_id": group_id})
        return {"issue_id": issue_id, "mapping_id": mapping_id, "review_state": "CANDIDATE" if mapping_id else None}


def review_issue_mapping(db_path: str | Path, mapping_id: str, review_state: str,
                         reviewer_user_id: int) -> dict[str, Any]:
    if review_state not in {"CANDIDATE", "CONFIRMED", "REJECTED"}:
        raise InputError("Invalid review_state")
    with closing(_connect(db_path)) as conn, conn:
        row = conn.execute("""SELECT m.id, i.repository_id FROM issue_cluster_mapping m
            JOIN issue i ON i.id=m.issue_id WHERE m.id=?""", (mapping_id,)).fetchone()
        if row is None:
            raise InputError("IssueClusterMapping not found")
        conn.execute("UPDATE issue_cluster_mapping SET review_state=?, reviewed_by=? WHERE id=?",
                     (review_state, reviewer_user_id, mapping_id))
        record_audit_event(conn, row["repository_id"], "ISSUE_MAPPING_REVIEWED",
                           str(reviewer_user_id), mapping_id, {"review_state": review_state})
        return {"mapping_id": mapping_id, "review_state": review_state}


def invoke_bounded_model(db_path: str | Path, repository_id: int, prompt_context: str,
                         model_fn: Callable[[str], dict[str, Any]], *,
                         diagnosis_id: str | None = None,
                         requested_tools: list[str] | None = None) -> dict[str, Any]:
    """Invoke a read-only hypothesis model only when tenant opt-in and budget permit."""
    if requested_tools:
        disallowed = set(requested_tools) - ALLOWED_MODEL_TOOLS
        if disallowed:
            raise InputError(f"Disallowed model tools: {sorted(disallowed)}")
    redacted_prompt = redact(prompt_context)
    prompt_hash = _digest(redacted_prompt)
    now = int(time.time())
    inv_id = str(uuid.uuid4())

    with closing(_connect(db_path)) as conn, conn:
        repo = conn.execute("SELECT model_opt_in, installation_status FROM repository WHERE github_repo_id=?",
                            (repository_id,)).fetchone()
        if repo is None or not repo["model_opt_in"]:
            raise InputError("Model processing is disabled by tenant policy")
        if repo["installation_status"] != "ACTIVE":
            raise ConflictError("Installation is not active")
        conn.execute("INSERT OR IGNORE INTO model_budget (repository_id) VALUES (?)", (repository_id,))
        budget = conn.execute("SELECT max_calls, used_calls, reserved_calls FROM model_budget WHERE repository_id=?",
                              (repository_id,)).fetchone()
        if budget["used_calls"] + budget["reserved_calls"] >= budget["max_calls"]:
            raise ConflictError("Model budget exhausted")
        conn.execute("UPDATE model_budget SET reserved_calls=reserved_calls+1 WHERE repository_id=?",
                     (repository_id,))
        conn.execute("""INSERT INTO model_invocation (id, repository_id, diagnosis_id, status, prompt_hash, created_at)
            VALUES (?,?,?,'RESERVED',?,?)""", (inv_id, repository_id, diagnosis_id, prompt_hash, now))

    try:
        raw_response = model_fn(redacted_prompt)
        sanitized = json.loads(redact(json.dumps(raw_response, sort_keys=True)))
    except Exception:
        with closing(_connect(db_path)) as conn, conn:
            conn.execute("UPDATE model_budget SET reserved_calls=MAX(0, reserved_calls-1), used_calls=used_calls+1 WHERE repository_id=?",
                         (repository_id,))
            conn.execute("UPDATE model_invocation SET status='OUTCOME_UNKNOWN' WHERE id=?", (inv_id,))
        return {"invocation_id": inv_id, "status": "OUTCOME_UNKNOWN", "hypotheses": []}

    with closing(_connect(db_path)) as conn, conn:
        conn.execute("UPDATE model_budget SET reserved_calls=MAX(0, reserved_calls-1), used_calls=used_calls+1 WHERE repository_id=?",
                     (repository_id,))
        conn.execute("UPDATE model_invocation SET status='COMPLETED', response_json=? WHERE id=?",
                     (json.dumps(sanitized, sort_keys=True), inv_id))
    return {"invocation_id": inv_id, "status": "COMPLETED", "hypotheses": sanitized}
