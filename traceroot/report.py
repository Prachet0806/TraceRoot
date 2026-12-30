"""Deterministic report assembly, citations, deletion and Markdown rendering."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from .errors import InputError
from .redaction import REDACTION_VERSION, _digest
from .storage import _connect, record_audit_event
from .log_parser import FAILED_CONCLUSIONS, PARSER_VERSION


def _build_report(conn: sqlite3.Connection, repository_id: int, run_id: int,
                  attempt: int, source_type: str) -> dict[str, Any]:
    rows = conn.execute("""SELECT j.github_job_id, j.name, j.conclusion,
        e.id AS evidence_id, e.content_hash, e.availability, e.availability_reason,
        o.id AS observation_id, o.kind,
        o.error_class, o.test_name, o.message, o.line_start, o.line_end, o.fingerprint
        FROM job_execution j JOIN evidence_version e ON e.job_id=j.id
        LEFT JOIN observation o ON o.job_id=j.id AND o.evidence_id=e.id
        WHERE j.repository_id=? AND j.github_run_id=? AND j.attempt_number=?
          AND e.source_kind IN ('GITHUB_JOB_LOG', 'LOCAL_FIXTURE', 'JOB_LOG')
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
            if row["availability"] != "AVAILABLE":
                job_summaries[-1]["log_availability"] = row["availability"]
    missing = [row for row in job_summaries if row.get("log_availability")]
    failed = [row for row in job_summaries if row["conclusion"] in FAILED_CONCLUSIONS]
    reasons = {row["github_job_id"]: row["availability_reason"] for row in rows if row["availability"] != "AVAILABLE"}
    missing_limits = [
        f"Log for failed job {row['name']} ({row['github_job_id']}) was unavailable"
        + (f": {reasons[row['github_job_id']]}" if reasons.get(row["github_job_id"]) else "")
        + ". No observations could be extracted from it." for row in missing]
    return {"diagnosis_id": str(uuid.uuid4()), "repository_id": repository_id,
            "github_run_id": run_id, "attempt_number": attempt, "revision": 1,
            "snapshot_hash": snapshot_hash, "parser_version": PARSER_VERSION,
            "redaction_version": REDACTION_VERSION, "source_type": source_type,
            "disposition": "INCONCLUSIVE",
            "evidence_completeness": ("MISSING" if failed and len(missing) == len(failed)
                                      else "PARTIAL" if missing else "COMPLETE"),
            "jobs": job_summaries, "groups": list(groups.values()),
            "_input_manifest": manifest,
            "limitations": (["Fixture input is not authenticated GitHub data."]
                            if source_type == "LOCAL_FIXTURE" else
                            ["GitHub API collection does not verify the code actually checked out by a job."])
            + missing_limits + ["No baseline or causal verification was performed."]}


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
            for snapshot in conn.execute("SELECT id,manifest_json FROM analysis_snapshot WHERE repository_id=?",
                                         (row["repository_id"],)):
                manifest = json.loads(snapshot["manifest_json"])
                if (any(job[3] == evidence_id for job in manifest.get("jobs", []))
                        or evidence_id in manifest.get("comparison_evidence", [])
                        or evidence_id in manifest.get("diagnosis_evidence", [])):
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
                            if any(link["availability"] == "DELETED" for link in claim["evidence_links"]):
                                claim["text"] = "[DELETED]"
                                claim["strength"] = "UNSUPPORTED"
                                if claim["claim_type"] == "CAUSAL":
                                    report["disposition"] = "INCONCLUSIVE"
                                conn.execute("DELETE FROM claim WHERE id=?", (claim["claim_id"],))
                        ids = set(report.get("invalidated_evidence_ids", []))
                        ids.add(evidence_id)
                        report["invalidated_evidence_ids"] = sorted(ids)
                        warning = "One or more cited evidence versions were deleted; affected claims need re-evaluation."
                        if warning not in report["limitations"]:
                            report["limitations"].append(warning)
                        conn.execute("UPDATE diagnosis SET report_json=? WHERE id=?",
                                     (json.dumps(report, sort_keys=True), diagnosis["id"]))
            return affected


def expire_evidence(db_path: str | Path, now: int) -> int:
    """Delete evidence older than its repository's retention period; return the number deleted."""
    with closing(_connect(db_path)) as conn, conn:
        conn.execute("""DELETE FROM pending_job_evidence WHERE submission_id IN (
            SELECT s.id FROM job_submission s JOIN repository r ON r.github_repo_id=s.repository_id
            WHERE s.created_at < ? - r.retention_days * 86400)""", (now,))
        expired = [row[0] for row in conn.execute("""SELECT e.id FROM evidence_version e
            JOIN job_execution j ON j.id=e.job_id JOIN repository r ON r.github_repo_id=j.repository_id
            WHERE e.availability='AVAILABLE'
              AND COALESCE(e.created_at, j.completed_at_epoch) < ? - r.retention_days * 86400""", (now,))]
    for evidence_id in expired:
        delete_evidence(db_path, evidence_id, "RETENTION")
    return len(expired)


def markdown_report(report: dict[str, Any]) -> str:
    def escape(text: object) -> str:
        value = str(text).replace("<", "&lt;").replace(">", "&gt;")
        return re.sub(r"([\\`*_{}\[\]()#+|])", r"\\\1", value)

    lines = [f"# TraceRoot report: run {report['github_run_id']} attempt {report['attempt_number']}", "",
             f"Disposition: **{escape(report['disposition'])}**", "", "## Jobs", ""]
    for job in report["jobs"]:
        suffix = f", log {job['log_availability'].lower()}" if job.get("log_availability") else ""
        lines.append(f"- {escape(job['name'])}: {escape(job['conclusion'])} (job {job['github_job_id']}{suffix})")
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
            if claim.get("scope") == "JOB_FAILED_STEP":
                lines[-1] += " (job-level mechanism)"
            elif claim.get("scope") == "FAILED_STEP":
                lines[-1] += " (immediate failure mechanism)"
            if claim.get("scope") in {"FAILED_STEP", "JOB_FAILED_STEP"} or claim["claim_type"] == "COMPARATIVE":
                for link in claim["evidence_links"]:
                    span = link["span"]
                    source = "step metadata" if link.get("source_kind") == "STEP_TIMELINE" else "evidence"
                    lines.append(f"  - Job {link['job_id']}, {source} {link['evidence_version_id']}, "
                                 f"lines {span['line_start']}-{span['line_end']} ({link['availability']})")
    lines.extend(["", "## Limits", ""])
    lines.extend(f"- {escape(limit)}" for limit in report["limitations"])
    return "\n".join(lines) + "\n"
