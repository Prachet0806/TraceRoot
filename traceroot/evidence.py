"""Evidence storage, bounded JUnit parsing, unified test outcomes, and OIDC job submission."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Protocol

from .core import (ConflictError, InputError, QuarantineError, REDACTION_VERSION,
                   _connect, _digest, record_audit_event, redact)


MAX_JUNIT_BYTES = 1_000_000
MAX_TESTCASES = 5_000
JUNIT_PARSER_VERSION = "junit-xml-1"
_FORBIDDEN_XML = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


class EvidenceStore(Protocol):
    def put(self, key: str, content: str) -> str: ...
    def get(self, key: str) -> str: ...
    def delete(self, key: str) -> None: ...


class LocalEvidenceStore:
    """Content-addressed local directory store for canonical redacted evidence."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _safe_path(self, key: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", key):
            raise InputError("Invalid evidence storage key")
        target = (self.root / key).resolve()
        if target.parent != self.root.resolve():
            raise InputError("Path traversal rejected")
        return target

    def put(self, key: str, content: str) -> str:
        path = self._safe_path(key)
        path.write_text(content, encoding="utf-8")
        return key

    def get(self, key: str) -> str:
        path = self._safe_path(key)
        if not path.exists():
            raise InputError("Evidence object unavailable")
        return path.read_text(encoding="utf-8")

    def delete(self, key: str) -> None:
        path = self._safe_path(key)
        if path.exists():
            path.unlink()


def parse_junit_xml(raw_bytes: bytes, *, max_bytes: int = MAX_JUNIT_BYTES,
                    max_cases: int = MAX_TESTCASES) -> dict[str, Any]:
    """Parse bounded JUnit XML without external entities or network access."""
    if not isinstance(raw_bytes, bytes) or not raw_bytes or len(raw_bytes) > max_bytes:
        raise QuarantineError("JUnit payload empty or exceeds size limit")
    if b"\x00" in raw_bytes or _FORBIDDEN_XML.search(raw_bytes):
        raise QuarantineError("Hostile XML declaration rejected")
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeError as exc:
        raise QuarantineError("JUnit XML must be UTF-8") from exc
    redacted_xml = redact(text)
    try:
        root = ET.fromstring(redacted_xml)
    except ET.ParseError as exc:
        raise QuarantineError("Malformed JUnit XML") from exc
    if root.tag not in {"testsuite", "testsuites"}:
        raise QuarantineError("Unexpected JUnit root element")
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    outcomes: list[dict[str, Any]] = []
    truncated = False
    for suite in suites:
        for case in suite.findall("testcase"):
            if len(outcomes) >= max_cases:
                truncated = True
                break
            classname = redact(case.attrib.get("classname", ""))[:250]
            name = redact(case.attrib.get("name", ""))[:250]
            if not name:
                raise QuarantineError("JUnit testcase missing name")
            identity = f"{classname}::{name}" if classname else name
            if case.find("failure") is not None or case.find("error") is not None:
                status = "FAILED"
            elif case.find("skipped") is not None:
                status = "SKIPPED"
            else:
                status = "PASSED"
            outcomes.append({"test_identity": identity, "observed_status": status,
                             "retry_index": None})
        if truncated:
            break
    completeness = "PARTIAL" if truncated else "COMPLETE"
    return {"outcomes": outcomes, "completeness": completeness,
            "canonical_redacted_text": redacted_xml,
            "content_hash": _digest(redacted_xml),
            "parser_capabilities": "junit:pass_fail_skip"}


def get_test_outcomes(db_path: str | Path, job_execution_id: str) -> dict[str, Any]:
    """Unified test-outcome read contract; absent tests in partial manifests stay UNKNOWN."""
    with closing(_connect(db_path)) as conn:
        job = conn.execute("SELECT id, conclusion FROM job_execution WHERE id=?",
                           (job_execution_id,)).fetchone()
        if job is None:
            raise InputError("Job execution not found")
        coverage = conn.execute("SELECT * FROM test_coverage WHERE job_id=?",
                                (job_execution_id,)).fetchone()
        if coverage is None:
            return {"job_execution_id": job_execution_id, "coverage_state": "UNATTRIBUTED",
                    "totals": {"total": 0, "passed": 0, "failed": 0, "skipped": 0, "unknown": 0},
                    "outcomes": []}
        rows = conn.execute("""SELECT test_identity, observed_status, retry_index, observed_at,
            evidence_id, parser_capabilities, completeness
            FROM test_outcome WHERE job_id=? ORDER BY test_identity""",
            (job_execution_id,)).fetchall()
        outcomes = [{
            "test_identity_id": row["test_identity"],
            "observed_status": row["observed_status"],
            "retry_index": row["retry_index"] if row["retry_index"] is not None else "UNKNOWN",
            "observed_at": row["observed_at"],
            "source_evidence_version_id": row["evidence_id"],
            "parser_capabilities": row["parser_capabilities"],
            "completeness": row["completeness"],
        } for row in rows]
        return {
            "job_execution_id": job_execution_id,
            "coverage_state": coverage["completeness"],
            "totals": {"total": coverage["total_count"], "passed": coverage["passed_count"],
                       "failed": coverage["failed_count"], "skipped": coverage["skipped_count"],
                       "unknown": coverage["unknown_count"]},
            "outcomes": outcomes,
        }


def _b64url_decode(segment: str) -> bytes:
    padded = segment + "=" * (-len(segment) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def verify_oidc_jwt(token: str, *, expected_audience: str,
                    expected_issuer: str = "https://token.actions.githubusercontent.com",
                    key_resolver: Callable[[str], Any] | None = None,
                    now: int | None = None) -> dict[str, Any]:
    """Verify a GitHub Actions OIDC JWT signature (when key_resolver provided) and claims."""
    if not token or token.count(".") != 2 or "\n" in token or "\r" in token:
        raise InputError("Malformed OIDC bearer token")
    header_b64, payload_b64, sig_b64 = token.split(".")
    try:
        header = json.loads(_b64url_decode(header_b64))
        claims = json.loads(_b64url_decode(payload_b64))
        signature = _b64url_decode(sig_b64)
    except (ValueError, UnicodeError, json.JSONDecodeError) as exc:
        raise InputError("Invalid OIDC token encoding") from exc
    if not isinstance(header, dict) or not isinstance(claims, dict):
        raise InputError("Invalid OIDC token structure")
    if key_resolver is not None:
        if header.get("alg") != "RS256":
            raise InputError("Unsupported OIDC signing algorithm")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise InputError("Missing OIDC key ID")
        pub_key = key_resolver(kid)
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
        try:
            pub_key.verify(signature, f"{header_b64}.{payload_b64}".encode("ascii"),
                           padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature as exc:
            raise InputError("Invalid OIDC token signature") from exc
    current = int(time.time()) if now is None else now
    if claims.get("iss") != expected_issuer:
        raise InputError("Unexpected OIDC issuer")
    aud = claims.get("aud")
    if aud != expected_audience and not (isinstance(aud, list) and expected_audience in aud):
        raise InputError("Unexpected OIDC audience")
    exp = claims.get("exp")
    if not isinstance(exp, int) or exp <= current:
        raise InputError("Expired OIDC token")
    return claims


def submit_job_evidence(db_path: str | Path, bearer_token: str, payload_kind: str,
                        raw_body: bytes, *, expected_audience: str = "traceroot",
                        allowed_branches: frozenset[str] | None = None,
                        key_resolver: Callable[[str], Any] | None = None,
                        job_lookup: Callable[[int, int, int, int], dict[str, Any] | None] | None = None,
                        now: int | None = None) -> dict[str, Any]:
    """Accept job-authenticated JUNIT or CHECKOUT_ATTESTATION bound to OIDC claims."""
    if payload_kind not in {"JUNIT", "CHECKOUT_ATTESTATION"}:
        raise InputError("Unsupported payload_kind")
    claims = verify_oidc_jwt(bearer_token, expected_audience=expected_audience,
                             key_resolver=key_resolver, now=now)
    try:
        repo_id = int(claims["repository_id"])
        run_id = int(claims["run_id"])
        attempt = int(claims["run_attempt"])
        check_run_id = int(claims["check_run_id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise InputError("OIDC token missing required execution claims") from exc
    if claims.get("event_name") != "push":
        raise InputError("Job-authenticated submission in P0/P1 requires push event")
    ref = str(claims.get("ref", ""))
    branch = ref.removeprefix("refs/heads/")
    if allowed_branches is not None and branch not in allowed_branches:
        raise InputError("Branch not allowlisted for job submission")

    token_hash = hashlib.sha256(bearer_token.encode("utf-8")).hexdigest()
    payload_digest = hashlib.sha256(raw_body).hexdigest()
    idem_key = f"{repo_id}:{run_id}:{attempt}:{check_run_id}:{payload_kind}:{payload_digest}"
    ts = int(time.time()) if now is None else now

    with closing(_connect(db_path)) as conn, conn:
        prior = conn.execute("SELECT id, token_hash, payload_digest, attribution, evidence_id FROM job_submission WHERE idempotency_key=?",
                             (idem_key,)).fetchone()
        if prior:
            if prior["payload_digest"] != payload_digest:
                raise ConflictError("Idempotency key reused with different payload")
            return {"submission_id": prior["id"], "attribution": prior["attribution"],
                    "evidence_id": prior["evidence_id"], "duplicate": True}

        # Match check_run_id to job_execution in DB or via optional GitHub lookup
        job_row = conn.execute("""SELECT id, github_job_id FROM job_execution
            WHERE repository_id=? AND github_run_id=? AND attempt_number=? AND check_run_id=?""",
            (repo_id, run_id, attempt, check_run_id)).fetchone()
        if job_row is None and job_lookup is not None:
            looked_up = job_lookup(repo_id, run_id, attempt, check_run_id)
            if looked_up and looked_up.get("check_run_id") == check_run_id:
                job_row = conn.execute("""SELECT id, github_job_id FROM job_execution
                    WHERE repository_id=? AND github_run_id=? AND attempt_number=? AND github_job_id=?""",
                    (repo_id, run_id, attempt, looked_up["github_job_id"])).fetchone()

        if job_row is None:
            sub_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO job_submission VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (sub_id, idem_key, token_hash, repo_id, run_id, attempt, check_run_id,
                          payload_kind, payload_digest, "UNATTRIBUTED", None, ts))
            return {"submission_id": sub_id, "attribution": "UNATTRIBUTED", "evidence_id": None}

        job_id = job_row["id"]
        if payload_kind == "CHECKOUT_ATTESTATION":
            try:
                att = json.loads(raw_body)
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise InputError("Invalid checkout attestation JSON") from exc
            pre_sha = att.get("pre_test_sha")
            post_sha = att.get("post_test_sha")
            workflow_sha = att.get("workflow_sha")
            if (isinstance(pre_sha, str) and isinstance(post_sha, str) and pre_sha == post_sha
                    and len(pre_sha) >= 7 and isinstance(workflow_sha, str) and workflow_sha):
                checkout_status = "INSTRUMENTED_CHECKOUT"
                checked_out_sha = redact(pre_sha)[:64]
            elif isinstance(pre_sha, str) and pre_sha:
                checkout_status = "JOB_REPORTED"
                checked_out_sha = redact(pre_sha)[:64]
            else:
                checkout_status = "UNKNOWN"
                checked_out_sha = None
            conn.execute("UPDATE job_execution SET checked_out_sha=?, checkout_status=? WHERE id=?",
                         (checked_out_sha, checkout_status, job_id))
            sub_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO job_submission VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (sub_id, idem_key, token_hash, repo_id, run_id, attempt, check_run_id,
                          payload_kind, payload_digest, "JOB_SUBMITTED", None, ts))
            record_audit_event(conn, repo_id, "CHECKOUT_ATTESTED", "oidc_job", job_id,
                               {"checkout_status": checkout_status, "check_run_id": check_run_id})
            return {"submission_id": sub_id, "attribution": "JOB_SUBMITTED",
                    "checkout_status": checkout_status}

        # JUNIT submission
        try:
            parsed = parse_junit_xml(raw_body)
        except QuarantineError as exc:
            sub_id = str(uuid.uuid4())
            conn.execute("""INSERT INTO job_submission VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (sub_id, idem_key, token_hash, repo_id, run_id, attempt, check_run_id,
                          payload_kind, payload_digest, "QUARANTINED", None, ts))
            record_audit_event(conn, repo_id, "EVIDENCE_QUARANTINED", "oidc_job", sub_id,
                               {"reason": str(exc)})
            return {"submission_id": sub_id, "attribution": "QUARANTINED", "evidence_id": None}

        ev_id = str(uuid.uuid4())
        conn.execute("""INSERT INTO evidence_version
            (id, job_id, canonical_redacted_text, content_hash, redaction_version, parser_version,
             source_kind, availability, lineage_root, created_at)
            VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (ev_id, job_id, parsed["canonical_redacted_text"], parsed["content_hash"],
             REDACTION_VERSION, JUNIT_PARSER_VERSION, "JOB_SUBMITTED_JUNIT", "AVAILABLE", ev_id, ts))
        counts = {"PASSED": 0, "FAILED": 0, "SKIPPED": 0, "UNKNOWN": 0}
        for item in parsed["outcomes"]:
            counts[item["observed_status"]] += 1
            conn.execute("""INSERT INTO test_outcome VALUES (?,?,?,?,?,?,?,?,?)""",
                         (str(uuid.uuid4()), job_id, ev_id, item["test_identity"],
                          item["observed_status"], item["retry_index"], ts,
                          parsed["parser_capabilities"], parsed["completeness"]))
        conn.execute("""INSERT OR REPLACE INTO test_coverage VALUES (?,?,?,?,?,?,?,?)""",
                     (job_id, ev_id, parsed["completeness"], len(parsed["outcomes"]),
                      counts["PASSED"], counts["FAILED"], counts["SKIPPED"], counts["UNKNOWN"]))
        sub_id = str(uuid.uuid4())
        conn.execute("""INSERT INTO job_submission VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (sub_id, idem_key, token_hash, repo_id, run_id, attempt, check_run_id,
                      payload_kind, payload_digest, "JOB_SUBMITTED", ev_id, ts))
        return {"submission_id": sub_id, "attribution": "JOB_SUBMITTED",
                "evidence_id": ev_id, "completeness": parsed["completeness"]}
