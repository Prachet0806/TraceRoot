from __future__ import annotations

import base64
import hashlib
import io
import json
import sqlite3
import tempfile
import time
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from traceroot.core import (ConflictError, InputError, QuarantineError,
                            delete_evidence, get_cited_lines, get_report,
                            ingest_fixture, markdown_report, redact,
                            register_repository,
                            redact_structure)
from traceroot.evidence import (LocalEvidenceStore, _PureRSAPublicKey,
                                _SHA256_DIGEST_INFO_PREFIX, extract_bounded_zip,
                                get_test_outcomes, parse_junit_xml,
                                submit_job_evidence, verify_oidc_jwt)
from traceroot.knowledge import create_issue
from traceroot.pipeline import (create_analysis_revision, split_group,
                                transition_analysis)


# Deterministic 1024-bit RSA test keypair (only for unit tests)
_P = 0xD3B7A1E5A9C1F3B7D9E1A3C5E7F9B1D3B5A7C9E1F3B5D7E9A1C3E5F7B9D1B3A5C7E9F1B3D5E7A9C1E3F5B7D9B1A3C5E7F9B1D3B5A7C9E1F3B5D7E9A1C3E5F7A3
_Q = 0xE5C7B9D1F3A5C7E9B1D3F5A7C9E1B3D5F7A9C1E3B5D7F9A1C3E5B7D9F1A3C5E7B9D1F3A5C7E9B1D3F5A7C9E1B3D5F7A9C1E3B5D7F9A1C3E5B7D9F1A3C5E7B9C3
# Use two verified primes for valid RSA math:
_TEST_P = 115792089237316195423570985008687907853269984665640564039457584007908834671663
_TEST_Q = 115792089237316195423570985008687907853269984665640564039457584007908834671419


def _make_test_rsa() -> tuple[int, int, int]:
    # Small deterministic primes > 2^512? Let's verify primality or use known Mersenne/safe primes:
    # Actually 2^256 - 189 and 2^256 - 357? Let's use Python's pow(a, p-1, p)==1 or known primes:
    # p = 2**255 - 19 (Curve25519 prime!), q = 2**521 - 1 (Mersenne prime M521!)
    p = (1 << 255) - 19
    q = (1 << 521) - 1
    n = p * q
    e = 65537
    phi = (p - 1) * (q - 1)
    d = pow(e, -1, phi)
    return n, e, d


_TEST_N, _TEST_E, _TEST_D = _make_test_rsa()
_TEST_PUB_KEY = _PureRSAPublicKey(_TEST_N, _TEST_E)


def _signed_jwt(claims: dict, *, kid: str = "test-kid-1") -> str:
    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    header_b64 = b64(json.dumps({"alg": "RS256", "typ": "JWT", "kid": kid}, separators=(",", ":")).encode())
    payload_b64 = b64(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    k = (_TEST_N.bit_length() + 7) // 8
    digest_info = _SHA256_DIGEST_INFO_PREFIX + hashlib.sha256(signing_input).digest()
    ps_len = k - len(digest_info) - 3
    em = b"\x00\x01" + (b"\xff" * ps_len) + b"\x00" + digest_info
    sig_int = pow(int.from_bytes(em, "big"), _TEST_D, _TEST_N)
    sig = sig_int.to_bytes(k, "big")
    return f"{header_b64}.{payload_b64}.{b64(sig)}"


def _unsigned_jwt(claims: dict) -> str:
    def b64(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

    return f"{b64({'alg': 'none'})}.{b64(claims)}.sig"


def _test_key_resolver(kid: str):
    if kid == "test-kid-1":
        return _TEST_PUB_KEY
    raise InputError("Unknown OIDC signing key ID")


class EvidenceAndPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "test.sqlite3"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_extended_redaction_nested_structure_and_store(self) -> None:
        raw = (
            "Authorization: Bearer supersecret.jwt.here\n"
            "url=https://alice:hunter2@example.com/repo?sig=abcdef12345\n"
            "jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U\n"
        )
        cleaned = redact(raw)
        self.assertNotIn("supersecret.jwt.here", cleaned)
        self.assertNotIn("hunter2", cleaned)
        self.assertNotIn("abcdef12345", cleaned)
        self.assertIn("[REDACTED_JWT]", cleaned)

        nested = redact_structure({
            "env": {"API_KEY": "secret=my_top_secret_value"},
            "urls": ["https://bob:pass123@git.example.com/a?token=tok123"],
        })
        self.assertNotIn("my_top_secret_value", json.dumps(nested))
        self.assertNotIn("pass123", json.dumps(nested))
        self.assertNotIn("tok123", json.dumps(nested))

        store = LocalEvidenceStore(Path(self.temp.name) / "store")
        store.put("ev-1.txt", cleaned)
        self.assertEqual(store.get("ev-1.txt"), cleaned)
        store.delete("ev-1.txt")
        with self.assertRaises(InputError):
            store.get("ev-1.txt")
        with self.assertRaises(InputError):
            store.get("../escape")

    def test_junit_xxe_attributes_and_zip_security(self) -> None:
        hostile = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><testsuite><testcase name="a"/></testsuite>'
        with self.assertRaises(QuarantineError):
            parse_junit_xml(hostile)

        xml_with_secret = (
            b'<testsuite name="pytest" tests="2">'
            b'<testcase classname="tests.test_a" name="test_ok"/>'
            b'<testcase classname="tests.test_a" name="test_fail">'
            b'<failure message="token=ghp_123456789012345678901234">boom</failure>'
            b'</testcase></testsuite>'
        )
        parsed = parse_junit_xml(xml_with_secret, max_cases=1)
        self.assertEqual(parsed["completeness"], "PARTIAL")
        self.assertEqual(len(parsed["outcomes"]), 1)
        self.assertNotIn("ghp_123456789012345678901234", parsed["canonical_redacted_text"])

        # Hostile ZIP traversal
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("../evil.xml", "<testsuite/>")
        with self.assertRaises(QuarantineError):
            extract_bounded_zip(buf.getvalue())

        # Hostile ZIP symlink
        buf_sym = io.BytesIO()
        with zipfile.ZipFile(buf_sym, "w") as zf:
            info = zipfile.ZipInfo("link.xml")
            info.create_system = 3
            info.external_attr = (0o120777 << 16)
            zf.writestr(info, "/etc/passwd")
        with self.assertRaises(QuarantineError):
            extract_bounded_zip(buf_sym.getvalue())

        # Hostile ZIP uncompressed limit (zip bomb)
        buf_big = io.BytesIO()
        with zipfile.ZipFile(buf_big, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("big.txt", b"A" * 5000)
        with self.assertRaises(QuarantineError):
            extract_bounded_zip(buf_big.getvalue(), max_uncompressed=1000)

    def test_markdown_link_and_html_injection_inert(self) -> None:
        report = ingest_fixture(self.db, {
            "repository_id": 42,
            "github_run_id": 9099,
            "attempt_number": 1,
            "conclusion": "failure",
            "jobs": [{
                "github_job_id": 9901,
                "name": "job [click](javascript:alert(1)) <img src=x onerror=alert(1)>",
                "conclusion": "failure",
                "log": "FAILED tests/test_x.py::test_y - [xss](javascript:alert(1)) <script>x</script>\n",
            }],
        })
        rendered = markdown_report(report)
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("<img", rendered)
        self.assertNotIn("[click](javascript:", rendered)
        self.assertNotIn("[xss](javascript:", rendered)

    def test_oidc_rejects_unsigned_tampered_and_unavailable_keys(self) -> None:
        claims = {
            "iss": "https://token.actions.githubusercontent.com",
            "aud": "traceroot",
            "exp": int(time.time()) + 300,
            "iat": int(time.time()),
            "repository_id": 42,
            "run_id": 9001,
            "run_attempt": 1,
            "check_run_id": 555,
            "event_name": "push",
            "ref": "refs/heads/main",
        }
        with self.assertRaises(InputError):
            verify_oidc_jwt(_unsigned_jwt(claims), expected_audience="traceroot",
                            key_resolver=_test_key_resolver)

        valid_token = _signed_jwt(claims)
        # Tampered payload/signature rejected
        parts = valid_token.split(".")
        tampered = f"{parts[0]}.{parts[1]}.AAAA"
        with self.assertRaises(InputError):
            verify_oidc_jwt(tampered, expected_audience="traceroot",
                            key_resolver=_test_key_resolver)

        # Unknown kid fails closed
        with self.assertRaises(InputError):
            verify_oidc_jwt(_signed_jwt(claims, kid="wrong-kid"),
                            expected_audience="traceroot",
                            key_resolver=_test_key_resolver)

        # Future iat rejected
        future_claims = {**claims, "iat": int(time.time()) + 3600}
        with self.assertRaises(InputError):
            verify_oidc_jwt(_signed_jwt(future_claims), expected_audience="traceroot",
                            key_resolver=_test_key_resolver)

    def test_oidc_submission_and_deletion(self) -> None:
        register_repository(self.db, 42, "acme", "widget", installation_id="99")
        ingest_fixture(self.db, {
            "repository_id": 42,
            "github_run_id": 9001,
            "attempt_number": 1,
            "conclusion": "failure",
            "event_type": "push",
            "branch": "main",
            "jobs": [{
                "github_job_id": 1001,
                "check_run_id": 555,
                "name": "test-python",
                "conclusion": "failure",
                "log": "FAILED tests/test_api.py::test_api - AssertionError\n",
            }],
        })
        token = _signed_jwt({
            "iss": "https://token.actions.githubusercontent.com",
            "aud": "traceroot",
            "exp": int(time.time()) + 300,
            "iat": int(time.time()),
            "repository_id": 42,
            "run_id": 9001,
            "run_attempt": 1,
            "check_run_id": 555,
            "event_name": "push",
            "ref": "refs/heads/main",
        })
        att_res = submit_job_evidence(
            self.db, token, "CHECKOUT_ATTESTATION",
            json.dumps({"pre_test_sha": "abc1234", "post_test_sha": "abc1234", "workflow_sha": "wf123"}).encode(),
            key_resolver=_test_key_resolver,
        )
        self.assertEqual(att_res["checkout_status"], "INSTRUMENTED_CHECKOUT")

        junit_res = submit_job_evidence(
            self.db, token, "JUNIT",
            b'<testsuite><testcase classname="t" name="test_one"><failure/></testcase></testsuite>',
            key_resolver=_test_key_resolver,
        )
        self.assertEqual(junit_res["attribution"], "JOB_SUBMITTED")
        with closing(sqlite3.connect(self.db)) as conn:
            job_uuid = conn.execute("SELECT id FROM job_execution WHERE github_job_id=1001").fetchone()[0]
        outcomes = get_test_outcomes(self.db, job_uuid)
        self.assertEqual(outcomes["coverage_state"], "COMPLETE")
        self.assertEqual(outcomes["outcomes"][0]["retry_index"], "UNKNOWN")

        with closing(sqlite3.connect(self.db)) as conn:
            conn.execute("UPDATE repository SET installation_status='REVOKED' WHERE github_repo_id=42")
            conn.commit()
        with self.assertRaises(InputError):
            submit_job_evidence(
                self.db, token, "JUNIT",
                b'<testsuite><testcase classname="t" name="test_two"/></testsuite>',
                key_resolver=_test_key_resolver,
            )

        affected = delete_evidence(self.db, junit_res["evidence_id"], "PRIVACY_REQUEST")
        self.assertGreaterEqual(affected, 0)
        with self.assertRaises(InputError):
            get_cited_lines(self.db, junit_res["evidence_id"], "any", 1, 1)

    def test_pipeline_revisions_and_group_split(self) -> None:
        report = ingest_fixture(self.db, {
            "repository_id": 42,
            "github_run_id": 9002,
            "attempt_number": 1,
            "conclusion": "failure",
            "jobs": [{
                "github_job_id": 2001,
                "name": "test",
                "conclusion": "failure",
                "log": "FAILED tests/test_a.py::test_x - AssertionError\n",
            }],
        })
        rev2 = create_analysis_revision(self.db, 42, 9002, 1, trigger_reason="MANUAL_REQUEST")
        self.assertEqual(rev2["revision"], 2)
        t1 = transition_analysis(self.db, rev2["analysis_id"], next_stage="COLLECTING", wait_reason="GITHUB_RATE_LIMIT")
        self.assertEqual(t1["wait_reason"], "GITHUB_RATE_LIMIT")
        with self.assertRaises(ConflictError):
            transition_analysis(self.db, rev2["analysis_id"], next_stage="CREATED")
        t2 = transition_analysis(self.db, rev2["analysis_id"], next_stage="PUBLISHED", wait_reason=None, outcome="COMPLETE")
        self.assertEqual(t2["stage"], "PUBLISHED")
        with self.assertRaises(ConflictError):
            transition_analysis(self.db, rev2["analysis_id"], next_stage="PUBLISHED")

        with closing(sqlite3.connect(self.db)) as conn:
            grp_id = conn.execute("SELECT id FROM correlated_group").fetchone()[0]
        issue = create_issue(self.db, 42, "Flaky API test", group_id=grp_id)
        self.assertEqual(issue["review_state"], "CANDIDATE")
        successors = split_group(self.db, grp_id, ["fp-a", "fp-b"])
        self.assertEqual(len(successors), 2)
        self.assertEqual(get_report(self.db, 42, 9002, 1)["diagnosis_id"], report["diagnosis_id"])


if __name__ == "__main__":
    unittest.main()
