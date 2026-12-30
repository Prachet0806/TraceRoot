#!/usr/bin/env python3
"""Phase 2 case recorder: sanitized identity and citation evidence for one attempt.

Usage (from the repository root):

    python scripts/phase2_record.py record --db DB OWNER REPO RUN_ID ATTEMPT \
        --case-id 2 [--expect expected.json] [--offline] [--output case-02.json]
    python scripts/phase2_record.py check-deletion --db DB EVIDENCE_ID [--backup FILE ...]

``record`` compares the stored report's repository/run/attempt/job IDs to
GitHub's attempt-specific API response and resolves every cited span by
evidence ID and canonical hash. The GitHub token comes from the same
environment as the worker (TRACEROOT_GITHUB_TOKEN or the App key variables)
and is never written. ``--offline`` skips GitHub (for example after
revocation). The record never contains log text, observation messages, claim
text or credentials: only IDs, hashes, counts, enums and booleans.

``check-deletion`` reports whether an evidence version's text or spans are
still retrievable from the active database and from each listed SQLite backup.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Mapping

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from traceroot.core import InputError, get_cited_lines, get_report  # noqa: E402
from traceroot.github import GitHubClient, GitHubError, Response  # noqa: E402

RECORD_VERSION = "phase2-case-record-1"
REDACTION_MARKERS = ("[REDACTED", "[REDACTED_JWT]", "[REDACTED PRIVATE KEY]")
EXPECTATION_KEYS = ("conclusion", "job_count", "failed_job_count", "min_citations",
                    "observation_kinds", "disposition", "work_status", "installation_status",
                    "min_duplicate_job_names", "min_attempt_rows", "report_present",
                    "min_webhook_deliveries", "max_webhook_deliveries", "max_work_attempts",
                    "min_work_attempts", "work_command_kind", "work_last_error",
                    "max_user_roles_remaining", "max_open_work_items")


class CountingTransport:
    """Wraps a transport and counts requests; records paths, never headers."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.calls = 0

    def request(self, url: str, headers: Mapping[str, str], limit: int) -> Response:
        self.calls += 1
        return self.inner.request(url, headers, limit)


def _ro(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    if not path.is_file():
        raise InputError("Database file not found")
    conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _iso_epoch(value: Any) -> int | None:
    if not isinstance(value, str):
        return None
    from datetime import datetime
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _citations(report: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for group in report.get("groups", []):
        for observation in group.get("observations", []):
            cite = observation.get("citation") or {}
            found.append({"source": "observation", "job_id": group.get("job_id"),
                          "kind": observation.get("kind"),
                          "evidence_version_id": cite.get("evidence_version_id"),
                          "content_hash": cite.get("content_hash"),
                          "line_start": cite.get("line_start"), "line_end": cite.get("line_end")})
    for claim in report.get("claims", []) or []:
        for link in claim.get("evidence_links", []) or []:
            span = link.get("span") or {}
            found.append({"source": "claim", "claim_type": claim.get("claim_type"),
                          "job_id": link.get("job_id"),
                          "evidence_version_id": link.get("evidence_version_id"),
                          "content_hash": link.get("content_hash"),
                          "line_start": span.get("line_start"), "line_end": span.get("line_end"),
                          "availability": link.get("availability")})
    return found


def _resolve_citation(conn: sqlite3.Connection, db_path: str | Path, cite: dict[str, Any],
                      repository_id: int, run_id: int, attempt: int) -> dict[str, Any]:
    out = {key: cite.get(key) for key in ("source", "kind", "claim_type", "job_id",
                                          "evidence_version_id", "content_hash",
                                          "line_start", "line_end") if cite.get(key) is not None}
    ev_id, content_hash = cite.get("evidence_version_id"), cite.get("content_hash")
    start, end = cite.get("line_start"), cite.get("line_end")
    if not (isinstance(ev_id, str) and isinstance(content_hash, str)
            and isinstance(start, int) and isinstance(end, int)):
        out.update(resolved=False, reason="CITATION_FIELDS_MISSING")
        return out
    row = conn.execute("""SELECT e.content_hash, e.canonical_redacted_text, e.availability,
            e.source_kind, j.repository_id, j.github_run_id, j.attempt_number, j.github_job_id
        FROM evidence_version e JOIN job_execution j ON j.id=e.job_id WHERE e.id=?""",
        (ev_id,)).fetchone()
    if row is None:
        out.update(resolved=False, reason="EVIDENCE_NOT_FOUND")
        return out
    out["source_kind"] = row["source_kind"]
    out["same_attempt"] = (row["repository_id"], row["github_run_id"], row["attempt_number"]) == (
        repository_id, run_id, attempt)
    out["same_job"] = cite.get("job_id") is None or row["github_job_id"] == cite.get("job_id")
    out["stored_hash_matches"] = row["content_hash"] == content_hash
    out["canonical_hash_verified"] = _sha256(row["canonical_redacted_text"]) == content_hash
    span = conn.execute("""SELECT 1 FROM evidence_span WHERE evidence_id=? AND line_start=?
        AND line_end=? AND content_hash=?""", (ev_id, start, end, content_hash)).fetchone()
    out["span_row_present"] = span is not None
    try:
        text = get_cited_lines(db_path, ev_id, content_hash, start, end)
        out["span_retrievable"] = bool(text.strip())
        out["span_sha256"] = _sha256(text)
    except InputError as exc:
        out["span_retrievable"] = False
        out["reason"] = str(exc)
    out["resolved"] = bool(out["same_attempt"] and out["same_job"] and out["stored_hash_matches"]
                           and out["canonical_hash_verified"] and out["span_retrievable"])
    return out


def _local_state(conn: sqlite3.Connection, repository_id: int, run_id: int, attempt: int) -> dict[str, Any]:
    repo = conn.execute("""SELECT installation_id, installation_status, retention_days
        FROM repository WHERE github_repo_id=?""", (repository_id,)).fetchone()
    attempt_row = conn.execute("""SELECT conclusion, workflow_id, event_type, head_sha
        FROM run_attempt WHERE repository_id=? AND github_run_id=? AND attempt_number=?""",
        (repository_id, run_id, attempt)).fetchone()
    attempt_rows = conn.execute("""SELECT attempt_number, conclusion FROM run_attempt
        WHERE repository_id=? AND github_run_id=? ORDER BY attempt_number""",
        (repository_id, run_id)).fetchall()
    jobs = conn.execute("""SELECT github_job_id, name, conclusion FROM job_execution
        WHERE repository_id=? AND github_run_id=? AND attempt_number=? ORDER BY github_job_id""",
        (repository_id, run_id, attempt)).fetchall()
    work = conn.execute("""SELECT id, status, attempts, last_error, command_kind FROM work_item
        WHERE repository_id=? AND github_run_id=? AND attempt_number=?""",
        (repository_id, run_id, attempt)).fetchone()
    deliveries = conn.execute("""SELECT delivery_id, received_at FROM webhook_delivery
        WHERE repository_id=? AND github_run_id=? AND attempt_number=? ORDER BY received_at""",
        (repository_id, run_id, attempt)).fetchall()
    audits = conn.execute("""SELECT event_type, COUNT(*) AS n FROM audit_event
        WHERE repository_id=? GROUP BY event_type ORDER BY event_type""", (repository_id,)).fetchall()
    roles = conn.execute("""SELECT COUNT(*) FROM user_role u JOIN repository r ON r.id=u.repository_id
        WHERE r.github_repo_id=?""", (repository_id,)).fetchone()[0]
    open_work = conn.execute("""SELECT COUNT(*) FROM work_item WHERE repository_id=?
        AND status IN ('PENDING','IN_PROGRESS')""", (repository_id,)).fetchone()[0]
    return {
        "repository": ({"installation_id": repo["installation_id"],
                        "installation_status": repo["installation_status"],
                        "retention_days": repo["retention_days"]} if repo else None),
        "run_attempt": dict(attempt_row) if attempt_row else None,
        "attempt_rows": [dict(row) for row in attempt_rows],
        "jobs": [dict(row) for row in jobs],
        "work_item": dict(work) if work else None,
        "webhook_deliveries": [dict(row) for row in deliveries],
        "audit_event_counts": {row["event_type"]: row["n"] for row in audits},
        "user_roles_remaining": roles,
        "open_work_items_for_repository": open_work,
    }


def _published_at(conn: sqlite3.Connection, repository_id: int, diagnosis_id: str | None) -> int | None:
    if not diagnosis_id:
        return None
    row = conn.execute("""SELECT created_at FROM audit_event WHERE repository_id=?
        AND event_type='DIAGNOSIS_PUBLISHED' AND target_id=?""", (repository_id, diagnosis_id)).fetchone()
    return row["created_at"] if row else None


def _compare_github(api: dict[str, Any], report: dict[str, Any] | None, local: dict[str, Any],
                    repository_id: int, run_id: int, attempt: int) -> dict[str, Any]:
    api_jobs = {job["github_job_id"]: job for job in api["jobs"] if isinstance(job.get("github_job_id"), int)}
    stored_jobs = {job["github_job_id"]: job for job in local["jobs"]}
    report_jobs = {job["github_job_id"]: job for job in (report or {}).get("jobs", [])}
    checks = {
        "repository_id_match": api.get("repository_id") == repository_id == api.get("run_repository_id"),
        "run_id_match": api.get("github_run_id") == run_id,
        "attempt_match": api.get("attempt_number") == attempt,
        "api_jobs_belong_to_attempt": all(
            job.get("run_id") == run_id and job.get("run_attempt") in (None, attempt)
            for job in api["jobs"]),
        "stored_job_ids_match": set(stored_jobs) == set(api_jobs),
        "report_job_ids_match": report is not None and set(report_jobs) == set(api_jobs),
        "job_conclusions_match": all(
            api_jobs[job_id].get("conclusion") == stored_jobs[job_id]["conclusion"]
            for job_id in stored_jobs if job_id in api_jobs),
        "conclusion_match": (local["run_attempt"] or {}).get("conclusion") == api.get("conclusion"),
        "workflow_id_match": (local["run_attempt"] or {}).get("workflow_id") == api.get("workflow_id"),
        "head_sha_match": (local["run_attempt"] or {}).get("head_sha") == api.get("head_sha"),
    }
    if report is not None:
        checks["report_identity_match"] = (report.get("repository_id"), report.get("github_run_id"),
                                           report.get("attempt_number")) == (repository_id, run_id, attempt)
    names: dict[str, list[int]] = {}
    for job_id, job in api_jobs.items():
        names.setdefault(str(job.get("name")), []).append(job_id)
    return {
        "checks": checks,
        "api": {"conclusion": api.get("conclusion"), "status": api.get("status"),
                "workflow_id": api.get("workflow_id"), "event": api.get("event"),
                "head_sha": api.get("head_sha"), "updated_at": api.get("updated_at"),
                "job_ids": sorted(api_jobs),
                "jobs": [{"github_job_id": job_id, "conclusion": api_jobs[job_id].get("conclusion")}
                         for job_id in sorted(api_jobs)]},
        "missing_from_store": sorted(set(api_jobs) - set(stored_jobs)),
        "unexpected_in_store": sorted(set(stored_jobs) - set(api_jobs)),
        "duplicate_job_names": sorted(len(ids) for ids in names.values() if len(ids) > 1),
    }


def _evaluate(expect: dict[str, Any], actual: dict[str, Any]) -> dict[str, Any]:
    results: dict[str, Any] = {}
    for key, expected in expect.items():
        if key not in EXPECTATION_KEYS:
            results[key] = {"expected": expected, "actual": None, "ok": False, "reason": "UNKNOWN_KEY"}
            continue
        value = actual.get(key)
        if key.startswith("min_"):
            ok = isinstance(value, int) and value >= expected
        elif key.startswith("max_"):
            ok = isinstance(value, int) and value <= expected
        elif key == "observation_kinds":
            ok = isinstance(value, list) and set(expected) <= set(value)
        else:
            ok = value == expected
        results[key] = {"expected": expected, "actual": value, "ok": ok}
    return results


def build_case_record(db_path: str | Path, owner: str, repo: str, run_id: int, attempt: int, *,
                      case_id: str, client: Any = None, transport: CountingTransport | None = None,
                      expect: dict[str, Any] | None = None,
                      context: dict[str, Any] | None = None,
                      clock: Callable[[], float] = time.time) -> dict[str, Any]:
    started = clock()
    with closing(_ro(db_path)) as conn:
        repo_row = conn.execute("""SELECT github_repo_id FROM repository
            WHERE owner=? COLLATE NOCASE AND name=? COLLATE NOCASE""", (owner, repo)).fetchone()
        if repo_row is None:
            raise InputError("Repository is not registered in this database")
        repository_id = repo_row["github_repo_id"]
        local = _local_state(conn, repository_id, run_id, attempt)
        try:
            report: dict[str, Any] | None = get_report(db_path, repository_id, run_id, attempt)
        except InputError:
            report = None
        citations = [_resolve_citation(conn, db_path, cite, repository_id, run_id, attempt)
                     for cite in (_citations(report) if report else [])]
        redaction: dict[str, int] = {}
        for row in conn.execute("""SELECT e.id, e.canonical_redacted_text FROM evidence_version e
                JOIN job_execution j ON j.id=e.job_id
                WHERE j.repository_id=? AND j.github_run_id=? AND j.attempt_number=?""",
                (repository_id, run_id, attempt)):
            count = row["canonical_redacted_text"].count("[REDACTED")
            if count:
                redaction[row["id"]] = count
        published_at = _published_at(conn, repository_id, (report or {}).get("diagnosis_id"))

    github: dict[str, Any]
    api_completed = None
    if client is None:
        github = {"skipped": "offline"}
    else:
        try:
            api = client.get_attempt_metadata(owner, repo, run_id, attempt)
            github = _compare_github(api, report, local, repository_id, run_id, attempt)
            api_completed = _iso_epoch(api.get("updated_at"))
        except GitHubError as exc:
            github = {"error": type(exc).__name__, "message": str(exc)}
    report_summary = None
    missing_fields: list[str] = []
    if report is not None:
        report_summary = {key: report.get(key) for key in (
            "diagnosis_id", "repository_id", "github_run_id", "attempt_number", "revision",
            "snapshot_hash", "analysis_snapshot_id", "parser_version", "redaction_version",
            "source_type", "disposition")}
        report_summary["jobs"] = [{"github_job_id": job.get("github_job_id"),
                                   "conclusion": job.get("conclusion")} for job in report.get("jobs", [])]
        report_summary["group_count"] = len(report.get("groups", []))
        report_summary["claim_count"] = len(report.get("claims", []) or [])
        report_summary["limitation_count"] = len(report.get("limitations", []))
        report_summary["invalidated_evidence_ids"] = report.get("invalidated_evidence_ids", [])
        missing_fields = [key for key, value in report_summary.items() if value is None]
    for key in ("workflow_id", "head_sha", "event_type"):
        if local["run_attempt"] is not None and local["run_attempt"].get(key) is None:
            missing_fields.append(f"run_attempt.{key}")

    kinds = sorted({cite["kind"] for cite in citations if cite.get("kind")})
    first_delivery = local["webhook_deliveries"][0]["received_at"] if local["webhook_deliveries"] else None
    work = local["work_item"] or {}
    jobs = local["jobs"]
    actual = {
        "conclusion": (local["run_attempt"] or {}).get("conclusion"),
        "job_count": len(jobs),
        "failed_job_count": sum(1 for job in jobs if job["conclusion"] in ("failure", "timed_out")),
        "min_citations": len(citations),
        "observation_kinds": kinds,
        "disposition": (report or {}).get("disposition"),
        "work_status": work.get("status"),
        "installation_status": (local["repository"] or {}).get("installation_status"),
        "min_duplicate_job_names": max(github.get("duplicate_job_names") or [0]),
        "min_attempt_rows": len(local["attempt_rows"]),
        "report_present": report is not None,
        "min_webhook_deliveries": len(local["webhook_deliveries"]),
        "max_webhook_deliveries": len(local["webhook_deliveries"]),
        "max_work_attempts": work.get("attempts"),
        "min_work_attempts": work.get("attempts"),
        "work_command_kind": work.get("command_kind"),
        "work_last_error": work.get("last_error"),
        "max_user_roles_remaining": local["user_roles_remaining"],
        "max_open_work_items": local["open_work_items_for_repository"],
    }
    expectations = _evaluate(expect or {}, actual)
    identity_ok = None if "checks" not in github else all(github["checks"].values())
    citations_ok = all(cite["resolved"] for cite in citations) if citations else None
    expectations_ok = all(item["ok"] for item in expectations.values()) if expectations else None
    verdicts = [value for value in (identity_ok, citations_ok, expectations_ok) if value is not None]
    record = {
        "record_version": RECORD_VERSION,
        "case_id": case_id,
        "recorded_at": int(started),
        "context": context or {},
        "target": {"owner": owner, "repo": repo, "repository_id": repository_id,
                   "github_run_id": run_id, "attempt_number": attempt},
        "local": local,
        "report": report_summary,
        "github": github,
        "citations": citations,
        "redaction_findings": {"evidence_versions_with_markers": len(redaction),
                               "marker_count": sum(redaction.values())},
        "timing": {"api_completed_at": api_completed, "first_delivery_at": first_delivery,
                   "report_published_at": published_at,
                   "completion_to_report_seconds": (published_at - api_completed
                                                    if published_at and api_completed else None),
                   "delivery_to_report_seconds": (published_at - first_delivery
                                                  if published_at and first_delivery else None)},
        "api_calls": transport.calls if transport else 0,
        "retries": max(0, (work.get("attempts") or 0) - 1),
        "missing_fields": missing_fields,
        "expectations": expectations,
        "verdict": {
            "identity_ok": identity_ok, "citations_ok": citations_ok,
            "expectations_ok": expectations_ok,
            "overall": "PASS" if verdicts and all(verdicts) else ("FAIL" if verdicts else "INCOMPLETE"),
        },
        "sanitization": {"contains_log_text": False, "contains_credentials": False},
    }
    return record


def assert_sanitized(record: dict[str, Any], forbidden: list[str]) -> None:
    """Fail closed if any forbidden value (token, secret) appears in the record."""
    encoded = json.dumps(record, sort_keys=True)
    for value in forbidden:
        if value and len(value) >= 8 and value in encoded:
            raise RuntimeError("Case record contains a forbidden value; not written")


def check_deletion(db_path: str | Path, evidence_id: str, backups: list[Path]) -> dict[str, Any]:
    def probe(path: Path) -> dict[str, Any]:
        try:
            with closing(_ro(path)) as conn:
                row = conn.execute("""SELECT length(canonical_redacted_text) AS n, availability
                    FROM evidence_version WHERE id=?""", (evidence_id,)).fetchone()
                spans = conn.execute("SELECT COUNT(*) FROM evidence_span WHERE evidence_id=?",
                                     (evidence_id,)).fetchone()[0]
                tomb = conn.execute("SELECT reason FROM evidence_tombstone WHERE evidence_id=?",
                                    (evidence_id,)).fetchone()
        except (sqlite3.Error, InputError) as exc:
            return {"path": path.name, "error": type(exc).__name__}
        if row is None:
            return {"path": path.name, "evidence_present": False, "text_retrievable": False}
        return {"path": path.name, "evidence_present": True, "availability": row["availability"],
                "text_retrievable": bool(row["n"]), "span_rows": spans,
                "tombstone_reason": tomb["reason"] if tomb else None}

    active = probe(Path(db_path))
    backup_results = [probe(path) for path in backups]
    retrievable = [item["path"] for item in [active, *backup_results] if item.get("text_retrievable")]
    return {"evidence_id": evidence_id, "active": active, "backups": backup_results,
            "retrievable_in": retrievable, "deleted_everywhere": not retrievable}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="phase2_record")
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("--db", required=True, type=Path)
    rec.add_argument("owner")
    rec.add_argument("repo")
    rec.add_argument("github_run_id", type=int)
    rec.add_argument("attempt_number", type=int)
    rec.add_argument("--case-id", required=True)
    rec.add_argument("--expect", type=Path, help="JSON object of frozen expectations")
    rec.add_argument("--offline", action="store_true", help="Skip the GitHub comparison")
    rec.add_argument("--staging-host", default=os.environ.get("TRACEROOT_STAGING_HOST", ""))
    rec.add_argument("--deployment-commit", default=os.environ.get("TRACEROOT_DEPLOY_COMMIT", ""))
    rec.add_argument("--workflow-sha", default="", help="Blob/commit SHA of the reviewed workflow file")
    rec.add_argument("--output", type=Path, help="New file to write (default: stdout)")
    dele = sub.add_parser("check-deletion")
    dele.add_argument("--db", required=True, type=Path)
    dele.add_argument("evidence_id")
    dele.add_argument("--backup", type=Path, action="append", default=[])
    args = parser.parse_args(argv)
    try:
        if args.command == "check-deletion":
            result = check_deletion(args.db, args.evidence_id, args.backup)
            print(json.dumps(result, indent=2, sort_keys=True))
            return 0 if result["deleted_everywhere"] else 1
        expect = json.loads(args.expect.read_text(encoding="utf-8")) if args.expect else None
        if expect is not None and not isinstance(expect, dict):
            raise InputError("--expect must contain a JSON object")
        client = transport = None
        forbidden: list[str] = [os.environ.get("TRACEROOT_WEBHOOK_SECRET", ""),
                                os.environ.get("TRACEROOT_OPERATOR_TOKEN", "")]
        if not args.offline:
            from traceroot.app_auth import configured_token
            from traceroot.github import UrlTransport
            token = configured_token()
            forbidden.append(token)
            transport = CountingTransport(UrlTransport())
            client = GitHubClient(token, transport)
        record = build_case_record(
            args.db, args.owner, args.repo, args.github_run_id, args.attempt_number,
            case_id=args.case_id, client=client, transport=transport, expect=expect,
            context={"staging_host": args.staging_host, "deployment_commit": args.deployment_commit,
                     "workflow_sha": args.workflow_sha})
        assert_sanitized(record, forbidden)
        text = json.dumps(record, indent=2, sort_keys=True)
        if args.output:
            if args.output.exists():
                raise InputError("Output file already exists")
            args.output.write_text(text + "\n", encoding="utf-8")
        else:
            print(text)
        return 0 if record["verdict"]["overall"] != "FAIL" else 1
    except Exception as exc:  # report the type and message only; never a traceback with locals
        print(f"phase2_record: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
