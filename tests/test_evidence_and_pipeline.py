from __future__ import annotations

import base64
import json
import sqlite3
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

from traceroot.core import (ConflictError, InputError, delete_evidence,
                            get_cited_lines, get_report, ingest_fixture, redact)
from traceroot.evidence import (LocalEvidenceStore, get_test_outcomes,
                                parse_junit_xml, submit_job_evidence)
from traceroot.knowledge import create_issue
from traceroot.pipeline import (create_analysis_revision, split_group,
                                transition_analysis)


def _unsigned_jwt(claims: dict) -> str:
    def b64(obj: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

    return f"{b64({'alg': 'none'})}.{b64(claims)}.sig"


class EvidenceAndPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "test.sqlite3"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_extended_redaction_and_store(self) -> None:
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

        store = LocalEvidenceStore(Path(self.temp.name) / "store")
        store.put("ev-1.txt", cleaned)
        self.assertEqual(store.get("ev-1.txt"), cleaned)
        store.delete("ev-1.txt")
        with self.assertRaises(InputError):
            store.get("ev-1.txt")
        with self.assertRaises(InputError):
            store.get("../escape")

    def test_junit_xxe_quarantine_and_unified_test_outcomes(self) -> None:
        hostile = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><testsuite><testcase name="a"/></testsuite>'
        with self.assertRaises(InputError):
            parse_junit_xml(hostile)

        xml_bytes = (
            b'<testsuite name="pytest" tests="2">'
            b'<testcase classname="tests.test_a" name="test_ok"/>'
            b'<testcase classname="tests.test_a" name="test_fail"><failure message="boom"/></testcase>'
            b'</testsuite>'
        )
        parsed = parse_junit_xml(xml_bytes, max_cases=1)
        self.assertEqual(parsed["completeness"], "PARTIAL")
        self.assertEqual(len(parsed["outcomes"]), 1)

    def test_oidc_submission_and_deletion(self) -> None:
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
        token = _unsigned_jwt({
            "iss": "https://token.actions.githubusercontent.com",
            "aud": "traceroot",
            "exp": int(time.time()) + 300,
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
        )
        self.assertEqual(att_res["checkout_status"], "INSTRUMENTED_CHECKOUT")

        junit_res = submit_job_evidence(
            self.db, token, "JUNIT",
            b'<testsuite><testcase classname="t" name="test_one"><failure/></testcase></testsuite>',
        )
        self.assertEqual(junit_res["attribution"], "JOB_SUBMITTED")
        with closing(sqlite3.connect(self.db)) as conn:
            job_uuid = conn.execute("SELECT id FROM job_execution WHERE github_job_id=1001").fetchone()[0]
        outcomes = get_test_outcomes(self.db, job_uuid)
        self.assertEqual(outcomes["coverage_state"], "COMPLETE")
        self.assertEqual(outcomes["outcomes"][0]["retry_index"], "UNKNOWN")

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
