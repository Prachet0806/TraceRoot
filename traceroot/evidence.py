"""Evidence storage, bounded JUnit parsing, unified test outcomes, and OIDC job submission."""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from .core import (ConflictError, InputError, QuarantineError, REDACTION_VERSION,
                   _connect, _digest, record_audit_event, redact)


MAX_JUNIT_BYTES = 1_000_000
MAX_TESTCASES = 5_000
MAX_JWKS_BYTES = 262_144
JWKS_MIN_REFRESH_SECONDS = 60
GITHUB_OIDC_ISSUER = "https://token.actions.githubusercontent.com"
GITHUB_OIDC_JWKS_URL = "https://token.actions.githubusercontent.com/.well-known/jwks"
JUNIT_PARSER_VERSION = "junit-xml-2"
_FORBIDDEN_XML = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)


def _names_secret(name: str) -> bool:
    return redact(f"{name}=x") != f"{name}=x"


def _redact_xml(root: ET.Element) -> str:
    """Redact each value of a parsed document; redacting raw XML can swallow closing tags."""
    for element in root.iter():
        secret_property = element.tag == "property" and _names_secret(element.get("name", ""))
        for key, value in element.attrib.items():
            hidden = _names_secret(key) or (secret_property and key == "value")
            element.set(key, "[REDACTED]" if hidden else redact(value))
        if element.text:
            hidden = element.text.strip() and (secret_property or _names_secret(element.tag))
            element.text = "[REDACTED]" if hidden else redact(element.text)
        if element.tail:
            element.tail = redact(element.tail)
    return ET.tostring(root, encoding="unicode")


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
    try:
        root = ET.fromstring(text)
        redacted_xml = _redact_xml(root)
    except (ET.ParseError, RecursionError) as exc:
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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


_SHA256_DIGEST_INFO_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")


class _PureRSAPublicKey:
    """RFC 8017 RSASSA-PKCS1-v1_5 SHA-256 verifier when cryptography is unavailable."""

    def __init__(self, n: int, e: int) -> None:
        self.n = n
        self.e = e

    def verify_rs256(self, signature: bytes, signing_input: bytes) -> None:
        k = (self.n.bit_length() + 7) // 8
        if len(signature) != k:
            raise InputError("Invalid OIDC token signature")
        em = pow(int.from_bytes(signature, "big"), self.e, self.n).to_bytes(k, "big")
        digest_info = _SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(signing_input).digest()
        ps_len = k - len(digest_info) - 3
        if ps_len < 8:
            raise InputError("Invalid OIDC RSA key size")
        expected = b"\x00\x01" + (b"\xff" * ps_len) + b"\x00" + digest_info
        if not hmac.compare_digest(em, expected):
            raise InputError("Invalid OIDC token signature")


def _verify_rs256(pub_key: Any, signature: bytes, signing_input: bytes) -> None:
    if isinstance(pub_key, _PureRSAPublicKey):
        pub_key.verify_rs256(signature, signing_input)
        return
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding
    except ImportError as exc:
        raise InputError("cryptography package is required for OIDC verification") from exc
    try:
        pub_key.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise InputError("Invalid OIDC token signature") from exc


class GitHubOIDCJWKSResolver:
    """Fetch and cache GitHub Actions OIDC RSA public keys by key ID (kid), failing closed."""

    def __init__(self, jwks_url: str = GITHUB_OIDC_JWKS_URL, ttl_seconds: int = 3600) -> None:
        if not jwks_url.startswith("https://"):
            raise InputError("JWKS URL must use HTTPS")
        self.jwks_url = jwks_url
        self.ttl_seconds = ttl_seconds
        self._keys: dict[str, Any] = {}
        self._fetched_at = 0.0
        self._attempted_at = 0.0
        self._lock = threading.Lock()

    def _refresh(self) -> None:
        req = urllib.request.Request(self.jwks_url, headers={"User-Agent": "TraceRoot/0.1"})
        try:
            with urllib.request.build_opener(_NoRedirect).open(req, timeout=10) as resp:
                if resp.status != 200:
                    raise InputError("Failed to fetch OIDC JWKS")
                raw = resp.read(MAX_JWKS_BYTES + 1)
                if len(raw) > MAX_JWKS_BYTES:
                    raise InputError("OIDC JWKS response exceeds limit")
                payload = json.loads(raw)
        except (OSError, http.client.HTTPException, ValueError) as exc:
            raise InputError("OIDC JWKS retrieval failed") from exc
        keys = payload.get("keys") if isinstance(payload, dict) else None
        if not isinstance(keys, list):
            raise InputError("Invalid OIDC JWKS format")
        parsed: dict[str, Any] = {}
        for jwk in keys:
            if not isinstance(jwk, dict) or jwk.get("kty") != "RSA":
                continue
            kid = jwk.get("kid")
            n_b64, e_b64 = jwk.get("n"), jwk.get("e")
            if not isinstance(kid, str) or not isinstance(n_b64, str) or not isinstance(e_b64, str):
                continue
            try:
                n = int.from_bytes(_b64url_decode(n_b64), "big")
                e = int.from_bytes(_b64url_decode(e_b64), "big")
                parsed[kid] = _PureRSAPublicKey(n, e)
            except ValueError:
                continue
        self._keys = parsed
        self._fetched_at = time.time()

    def __call__(self, kid: str) -> Any:
        with self._lock:
            now = time.time()
            # Key IDs come from unverified tokens, so they must not control how often GitHub is called.
            if ((kid not in self._keys or now - self._fetched_at >= self.ttl_seconds)
                    and now - self._attempted_at >= JWKS_MIN_REFRESH_SECONDS):
                self._attempted_at = now
                self._refresh()
            if kid not in self._keys or now - self._fetched_at >= self.ttl_seconds:
                raise InputError("Unknown OIDC signing key ID")
            return self._keys[kid]


_DEFAULT_JWKS_RESOLVER = GitHubOIDCJWKSResolver()


def verify_oidc_jwt(token: str, *, expected_audience: str,
                    expected_issuer: str = GITHUB_OIDC_ISSUER,
                    key_resolver: Callable[[str], Any] | None = None,
                    now: int | None = None) -> dict[str, Any]:
    """Verify a GitHub Actions OIDC JWT signature (mandatory RS256) and claims."""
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
    if header.get("alg") != "RS256":
        raise InputError("Unsupported OIDC signing algorithm")
    kid = header.get("kid")
    if not isinstance(kid, str) or not kid:
        raise InputError("Missing OIDC key ID")
    resolver = key_resolver if key_resolver is not None else _DEFAULT_JWKS_RESOLVER
    pub_key = resolver(kid)
    if pub_key is None:
        raise InputError("OIDC signing key unavailable")
    _verify_rs256(pub_key, signature, f"{header_b64}.{payload_b64}".encode("ascii"))

    current = int(time.time()) if now is None else now
    if claims.get("iss") != expected_issuer:
        raise InputError("Unexpected OIDC issuer")
    aud = claims.get("aud")
    if aud != expected_audience and not (isinstance(aud, list) and expected_audience in aud):
        raise InputError("Unexpected OIDC audience")
    exp = claims.get("exp")
    if not isinstance(exp, int) or isinstance(exp, bool) or exp <= current:
        raise InputError("Expired OIDC token")
    iat = claims.get("iat")
    if isinstance(iat, int) and not isinstance(iat, bool) and iat > current + 60:
        raise InputError("OIDC token issued in the future")
    nbf = claims.get("nbf")
    if isinstance(nbf, int) and not isinstance(nbf, bool) and nbf > current + 60:
        raise InputError("OIDC token not yet valid")
    return claims


def submit_job_evidence(db_path: str | Path, bearer_token: str, payload_kind: str,
                        raw_body: bytes, *, expected_audience: str = "traceroot",
                        allowed_branches: frozenset[str] | None = None,
                        key_resolver: Callable[[str], Any] | None = None,
                        now: int | None = None) -> dict[str, Any]:
    """Accept job-authenticated JUNIT or CHECKOUT_ATTESTATION bound to OIDC claims.

    A job submits while it runs, before its attempt is collected. The redacted payload then
    waits in ``pending_job_evidence`` until ingestion calls ``attach_pending_evidence``.
    """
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
        active = conn.execute("""SELECT 1 FROM repository
            WHERE github_repo_id=? AND installation_status='ACTIVE'""",
            (repo_id,)).fetchone()
        if active is None:
            raise InputError("Repository is not registered and active")
        prior = conn.execute("SELECT id, token_hash, payload_digest, attribution, evidence_id FROM job_submission WHERE idempotency_key=?",
                             (idem_key,)).fetchone()
        if prior:
            if prior["payload_digest"] != payload_digest:
                raise ConflictError("Idempotency key reused with different payload")
            return {"submission_id": prior["id"], "attribution": prior["attribution"],
                    "evidence_id": prior["evidence_id"], "duplicate": True}

        sub_id = str(uuid.uuid4())

        def record(attribution: str, evidence_id: str | None = None) -> None:
            conn.execute("""INSERT INTO job_submission VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                         (sub_id, idem_key, token_hash, repo_id, run_id, attempt, check_run_id,
                          payload_kind, payload_digest, attribution, evidence_id, ts))

        try:
            payload = (parse_junit_xml(raw_body) if payload_kind == "JUNIT"
                       else _parse_attestation(raw_body))
        except QuarantineError as exc:
            record("QUARANTINED")
            record_audit_event(conn, repo_id, "EVIDENCE_QUARANTINED", "oidc_job", sub_id,
                               {"reason": str(exc)})
            return {"submission_id": sub_id, "attribution": "QUARANTINED", "evidence_id": None}

        job_row = conn.execute("""SELECT id FROM job_execution
            WHERE repository_id=? AND github_run_id=? AND attempt_number=? AND check_run_id=?""",
            (repo_id, run_id, attempt, check_run_id)).fetchone()
        if job_row is None:
            record("UNATTRIBUTED")
            conn.execute("INSERT INTO pending_job_evidence VALUES (?,?)",
                         (sub_id, json.dumps(payload, sort_keys=True)))
            return {"submission_id": sub_id, "attribution": "UNATTRIBUTED", "evidence_id": None}

        evidence_id = _attach(conn, repo_id, job_row["id"], check_run_id, payload_kind, payload, ts)
        record("JOB_SUBMITTED", evidence_id)
        result = {"submission_id": sub_id, "attribution": "JOB_SUBMITTED"}
        if payload_kind == "CHECKOUT_ATTESTATION":
            return {**result, "checkout_status": payload["checkout_status"]}
        return {**result, "evidence_id": evidence_id, "completeness": payload["completeness"]}


def _parse_attestation(raw_body: bytes) -> dict[str, Any]:
    try:
        att = json.loads(raw_body)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise InputError("Invalid checkout attestation JSON") from exc
    if not isinstance(att, dict):
        raise InputError("Invalid checkout attestation JSON")
    pre_sha, post_sha, workflow_sha = (att.get(k) for k in ("pre_test_sha", "post_test_sha", "workflow_sha"))
    if not isinstance(pre_sha, str) or not pre_sha:
        return {"checkout_status": "UNKNOWN", "checked_out_sha": None}
    verified = (isinstance(post_sha, str) and pre_sha == post_sha and len(pre_sha) >= 7
                and isinstance(workflow_sha, str) and workflow_sha)
    return {"checkout_status": "INSTRUMENTED_CHECKOUT" if verified else "JOB_REPORTED",
            "checked_out_sha": redact(pre_sha)[:64]}


def _attach(conn: sqlite3.Connection, repo_id: int, job_id: str, check_run_id: int, payload_kind: str,
            payload: dict[str, Any], ts: int) -> str | None:
    """Store one parsed submission on its collected job; return the new evidence ID, if any."""
    if payload_kind == "CHECKOUT_ATTESTATION":
        conn.execute("UPDATE job_execution SET checked_out_sha=?, checkout_status=? WHERE id=?",
                     (payload["checked_out_sha"], payload["checkout_status"], job_id))
        record_audit_event(conn, repo_id, "CHECKOUT_ATTESTED", "oidc_job", job_id,
                           {"checkout_status": payload["checkout_status"], "check_run_id": check_run_id})
        return None
    ev_id = str(uuid.uuid4())
    conn.execute("""INSERT INTO evidence_version
        (id, job_id, canonical_redacted_text, content_hash, redaction_version, parser_version,
         source_kind, availability, lineage_root, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (ev_id, job_id, payload["canonical_redacted_text"], payload["content_hash"],
         REDACTION_VERSION, JUNIT_PARSER_VERSION, "JOB_SUBMITTED_JUNIT", "AVAILABLE", ev_id, ts))
    counts = {"PASSED": 0, "FAILED": 0, "SKIPPED": 0, "UNKNOWN": 0}
    for item in payload["outcomes"]:
        counts[item["observed_status"]] += 1
        conn.execute("""INSERT INTO test_outcome VALUES (?,?,?,?,?,?,?,?,?)""",
                     (str(uuid.uuid4()), job_id, ev_id, item["test_identity"],
                      item["observed_status"], item["retry_index"], ts,
                      payload["parser_capabilities"], payload["completeness"]))
    conn.execute("""INSERT OR REPLACE INTO test_coverage VALUES (?,?,?,?,?,?,?,?)""",
                 (job_id, ev_id, payload["completeness"], len(payload["outcomes"]),
                  counts["PASSED"], counts["FAILED"], counts["SKIPPED"], counts["UNKNOWN"]))
    return ev_id


def attach_pending_evidence(conn: sqlite3.Connection, repository_id: int, run_id: int, attempt: int) -> None:
    """Attach submissions that arrived before their attempt was collected."""
    for row in conn.execute("""SELECT s.id, s.check_run_id, s.payload_kind, s.created_at, p.payload_json,
                j.id AS job_id
            FROM pending_job_evidence p JOIN job_submission s ON s.id=p.submission_id
            JOIN job_execution j USING (repository_id, github_run_id, attempt_number, check_run_id)
            WHERE s.repository_id=? AND s.github_run_id=? AND s.attempt_number=?
            ORDER BY s.created_at, s.id""", (repository_id, run_id, attempt)).fetchall():
        evidence_id = _attach(conn, repository_id, row["job_id"], row["check_run_id"], row["payload_kind"],
                              json.loads(row["payload_json"]), row["created_at"])
        conn.execute("UPDATE job_submission SET attribution='JOB_SUBMITTED', evidence_id=? WHERE id=?",
                     (evidence_id, row["id"]))
        conn.execute("DELETE FROM pending_job_evidence WHERE submission_id=?", (row["id"],))
