"""Atomic fixture/attempt ingestion into canonical redacted evidence."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from .claims import _failure_claims, _record_diagnosis_evidence, _store_claim
from .errors import ConflictError, InputError
from .redaction import REDACTION_VERSION, _digest, _require_int, _require_text, redact, redact_structure
from .report import _build_report
from .storage import _connect, record_audit_event
from .direct_diagnosis import RULE_VERSION
from .failure_reasoning import VERSION as REASONING_VERSION
from .log_parser import FAILED_CONCLUSIONS, PARSER_VERSION, parse_observations
from .step_evidence import normalize_steps


def ingest_fixture(db_path: str | Path, fixture: dict[str, Any], *,
                   authenticated_source: bool = False, evidence_mode: str = "explanation") -> dict[str, Any]:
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
            "steps": normalize_steps(raw_job.get("steps")),
            "environment_json": json.dumps(redact_structure(raw_job["environment"]), sort_keys=True) if isinstance(raw_job.get("environment"), dict) else None,
            "availability": "MISSING" if raw_job.get("log_status") == "UNAVAILABLE" and not canonical else "AVAILABLE",
            "availability_reason": (redact(raw_job["log_unavailable_reason"])[:200]
                                    if isinstance(raw_job.get("log_unavailable_reason"), str) else None),
        }
        prepared.append((github_job_id, name, job_conclusion, canonical, _digest(canonical),
                          parse_observations(canonical) if job_conclusion in FAILED_CONCLUSIONS else [],
                          job_meta))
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
                    AND j.github_job_id=? AND e.source_kind IN ('GITHUB_JOB_LOG', 'LOCAL_FIXTURE', 'JOB_LOG')
                    ORDER BY e.created_at ASC LIMIT 1""",
                    (repository_id, run_id, attempt, github_job_id)).fetchone()
                if existing:
                    if (existing[1], existing[2], existing[3]) != (name, job_conclusion, content_hash):
                        raise ConflictError("Existing job evidence differs; immutable attempt preserved")
                    _store_step_timeline(conn, existing[0], job_meta["steps"], now)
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
                     source_kind, availability, lineage_root, created_at, availability_reason)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (evidence_id, job_id, canonical, content_hash, REDACTION_VERSION, PARSER_VERSION,
                     "GITHUB_JOB_LOG" if authenticated_source else "LOCAL_FIXTURE", job_meta["availability"],
                     evidence_id, now, job_meta["availability_reason"]))
                _store_step_timeline(conn, job_id, job_meta["steps"], now)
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
            from .evidence import attach_pending_evidence  # evidence imports this module through core
            attach_pending_evidence(conn, repository_id, run_id, attempt)
            source_type = "GITHUB_API" if authenticated_source else "LOCAL_FIXTURE"
            report = _build_report(conn, repository_id, run_id, attempt, source_type)
            manifest = report.pop("_input_manifest")
            existing_report = conn.execute("""SELECT d.report_json, s.manifest_json
                FROM diagnosis d JOIN analysis_snapshot s ON s.id=d.snapshot_id
                WHERE d.repository_id=? AND d.github_run_id=? AND d.attempt_number=? AND d.revision=1""",
                (repository_id, run_id, attempt)).fetchone()
            if existing_report:
                previous_inputs = json.loads(existing_report["manifest_json"])
                previous_inputs.pop("direct_failure_rule_version", None)
                previous_inputs.pop("diagnosis_evidence", None)
                previous_inputs.pop("evidence_reasoning", None)
                previous_hash = _digest(json.dumps(previous_inputs, sort_keys=True, separators=(",", ":")))
                if previous_hash != report["snapshot_hash"]:
                    raise ConflictError("Published report inputs changed; revision required")
                return json.loads(existing_report["report_json"])

            claims = _failure_claims(conn, repository_id, run_id, attempt, evidence_mode=evidence_mode)
            direct = next((claim for claim in claims if claim["scope"] == "FAILED_STEP"), None)
            _record_diagnosis_evidence(manifest, claims)
            manifest["evidence_reasoning"] = f"{REASONING_VERSION}:{evidence_mode}"
            manifest["direct_failure_rule_version"] = RULE_VERSION
            report["snapshot_hash"] = _digest(json.dumps(manifest, sort_keys=True, separators=(",", ":")))
            snapshot_id = str(uuid.uuid4())
            conn.execute("INSERT INTO analysis_snapshot VALUES (?,?,?,?,?,?)",
                         (snapshot_id, repository_id, run_id, attempt, report["snapshot_hash"],
                          json.dumps(manifest, sort_keys=True)))
            report["analysis_snapshot_id"] = snapshot_id
            if claims:
                report["claims"] = claims
                for index, claim in enumerate(claims):
                    _store_claim(conn, snapshot_id, index, claim)
            if direct:
                report["disposition"] = direct["strength"]
                report["limitations"][-1] = "Passing-run comparison and change attribution were not performed."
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


def _store_step_timeline(conn: sqlite3.Connection, job_id: str, steps: list[dict], now: int) -> None:
    if not steps:
        return
    text = "\n".join(json.dumps(redact_structure(step), sort_keys=True) for step in steps)
    checksum = _digest(text)
    evidence_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"traceroot:step-timeline:{job_id}"))
    prior = conn.execute("SELECT content_hash FROM evidence_version WHERE id=?", (evidence_id,)).fetchone()
    if prior:
        if prior["content_hash"] != checksum:
            raise ConflictError("Existing step timeline differs; immutable attempt preserved")
        return
    conn.execute("""INSERT INTO evidence_version
        (id,job_id,canonical_redacted_text,content_hash,redaction_version,parser_version,
         source_kind,availability,lineage_root,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
                 (evidence_id, job_id, text, checksum, REDACTION_VERSION, RULE_VERSION,
                  "STEP_TIMELINE", "AVAILABLE", evidence_id, now))
