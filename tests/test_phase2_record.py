"""Phase 2 case recorder: sanitized identity/citation records from fake transports."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from traceroot.core import delete_evidence, ingest_fixture, register_repository
from traceroot.github import GitHubClient, Response
from traceroot.webhook import accept_webhook

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "recorder-fake-token-value"
MARKER = "RECORDERSECRETLINE"
LOG = (f"collecting ...\nFAILED tests/test_unit.py::test_assertion - AssertionError: {MARKER}\n"
       "password=hunter2hunter2\n")

spec = importlib.util.spec_from_file_location("phase2_record", ROOT / "scripts" / "phase2_record.py")
recorder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recorder)


def api_routes(job_ids: list[int], *, conclusion: str = "failure", repository_id: int = 42,
               attempt: int = 1, job_run_id: int = 9001) -> dict[str, Response]:
    jobs = [{"id": job_id, "run_id": job_run_id, "run_attempt": attempt, "name": "matrix-leg",
             "status": "completed", "conclusion": "failure" if index == 0 else "success"}
            for index, job_id in enumerate(job_ids)]
    return {
        f"/actions/runs/9001/attempts/{attempt}/jobs?per_page=100&page=1":
            Response(200, json.dumps({"jobs": jobs}).encode(), {}),
        f"/actions/runs/9001/attempts/{attempt}": Response(200, json.dumps({
            "id": 9001, "run_attempt": attempt, "workflow_id": 7, "conclusion": conclusion,
            "status": "completed", "event": "push", "head_sha": "b" * 40,
            "repository": {"id": repository_id}, "updated_at": "2026-12-01T00:00:00Z"}).encode(), {}),
        "/repos/acme/widget": Response(200, json.dumps({"id": repository_id}).encode(), {}),
    }


class Transport:
    def __init__(self, routes: dict[str, Response]) -> None:
        self.routes = routes
        self.urls: list[str] = []

    def request(self, url, headers, limit):
        self.urls.append(url)
        for suffix, response in self.routes.items():
            if url.endswith(suffix):
                return response
        raise AssertionError(url)


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"TRACEROOT_ALLOWED_WORKFLOW_IDS": "7"})
        self.env.start()
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "record.sqlite3"
        register_repository(self.db, 42, "acme", "widget", installation_id="99")
        self.report = ingest_fixture(self.db, {
            "repository_id": 42, "github_run_id": 9001, "attempt_number": 1, "workflow_id": 7,
            "conclusion": "failure", "event_type": "push", "head_sha": "b" * 40,
            "jobs": [{"github_job_id": 501, "name": "matrix-leg", "conclusion": "failure", "log": LOG},
                     {"github_job_id": 502, "name": "matrix-leg", "conclusion": "success", "log": ""}]},
            authenticated_source=True)

    def tearDown(self):
        self.temp.cleanup()
        self.env.stop()

    def record(self, routes, **kwargs):
        transport = recorder.CountingTransport(Transport(routes))
        client = GitHubClient(TOKEN, transport)
        return recorder.build_case_record(self.db, "acme", "widget", 9001, 1, case_id="6",
                                          client=client, transport=transport, **kwargs)

    def test_matching_attempt_passes_and_is_sanitized(self):
        expect = {"conclusion": "failure", "job_count": 2, "failed_job_count": 1, "min_citations": 1,
                  "min_duplicate_job_names": 2, "report_present": True}
        record = self.record(api_routes([501, 502]), expect=expect)
        self.assertEqual(record["verdict"]["overall"], "PASS", json.dumps(record, indent=1))
        self.assertTrue(all(record["github"]["checks"].values()))
        self.assertTrue(record["citations"])
        self.assertTrue(all(c["canonical_hash_verified"] and c["same_attempt"] for c in record["citations"]))
        self.assertEqual(record["api_calls"], 3)
        self.assertGreaterEqual(record["redaction_findings"]["marker_count"], 1)
        encoded = json.dumps(record)
        for forbidden in (MARKER, "hunter2", TOKEN, "AssertionError"):
            self.assertNotIn(forbidden, encoded)
        recorder.assert_sanitized(record, [TOKEN])

    def test_identity_mismatches_fail(self):
        self.assertEqual(self.record(api_routes([501, 503]))["verdict"]["overall"], "FAIL")
        mismatch = self.record(api_routes([501, 502], repository_id=43))
        self.assertFalse(mismatch["github"]["checks"]["repository_id_match"])
        other_run = self.record(api_routes([501, 502], job_run_id=1234))
        self.assertFalse(other_run["github"]["checks"]["api_jobs_belong_to_attempt"])
        concl = self.record(api_routes([501, 502], conclusion="success"))
        self.assertFalse(concl["github"]["checks"]["conclusion_match"])

    def test_cross_attempt_citation_is_detected(self):
        ingest_fixture(self.db, {"repository_id": 42, "github_run_id": 9001, "attempt_number": 2,
                                 "workflow_id": 7, "conclusion": "failure",
                                 "jobs": [{"github_job_id": 601, "name": "unit", "conclusion": "failure",
                                           "log": "FAILED tests/test_x.py::test_x - AssertionError\n"}]},
                       authenticated_source=True)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            other = conn.execute("""SELECT e.id, e.content_hash FROM evidence_version e
                JOIN job_execution j ON j.id=e.job_id WHERE j.attempt_number=2""").fetchone()
            row = conn.execute("""SELECT id, report_json FROM diagnosis WHERE attempt_number=1""").fetchone()
            report = json.loads(row[1])
            cite = report["groups"][0]["observations"][0]["citation"]
            cite["evidence_version_id"], cite["content_hash"] = other
            conn.execute("UPDATE diagnosis SET report_json=? WHERE id=?", (json.dumps(report), row[0]))
        record = self.record(api_routes([501, 502]))
        tampered = [c for c in record["citations"] if c["source"] == "observation"][0]
        self.assertFalse(tampered["same_attempt"])
        self.assertFalse(tampered["resolved"])
        self.assertEqual(record["verdict"]["overall"], "FAIL")

    def test_offline_revocation_record_and_failed_expectation(self):
        body = json.dumps({"action": "deleted", "installation": {"id": 99}}).encode()
        import hashlib
        import hmac
        sig = "sha256=" + hmac.new(b"s3cret-value", body, hashlib.sha256).hexdigest()
        accept_webhook(self.db, body, sig, "revoke-1", "installation", "s3cret-value")
        record = recorder.build_case_record(self.db, "acme", "widget", 9001, 1, case_id="10",
                                            expect={"installation_status": "REVOKED",
                                                    "work_status": "COMPLETED"})
        self.assertEqual(record["github"], {"skipped": "offline"})
        self.assertEqual(record["local"]["repository"]["installation_status"], "REVOKED")
        self.assertEqual(record["local"]["audit_event_counts"]["INSTALLATION_REVOKED"], 1)
        self.assertEqual(record["local"]["user_roles_remaining"], 0)
        self.assertTrue(record["expectations"]["installation_status"]["ok"])
        self.assertFalse(record["expectations"]["work_status"]["ok"])
        self.assertEqual(record["verdict"]["overall"], "FAIL")

    def test_check_deletion_reports_backups(self):
        evidence_id = self.report["groups"][0]["observations"][0]["citation"]["evidence_version_id"]
        backup = Path(self.temp.name) / "pre-delete.sqlite3"
        with closing(sqlite3.connect(self.db)) as src, closing(sqlite3.connect(backup)) as dst:
            src.backup(dst)
        delete_evidence(self.db, evidence_id, "PRIVACY_REQUEST")
        result = recorder.check_deletion(self.db, evidence_id, [backup])
        self.assertFalse(result["active"]["text_retrievable"])
        self.assertEqual(result["active"]["tombstone_reason"], "PRIVACY_REQUEST")
        self.assertEqual(result["retrievable_in"], ["pre-delete.sqlite3"])
        self.assertFalse(result["deleted_everywhere"])

    def test_cli_offline_writes_new_file_only(self):
        out = Path(self.temp.name) / "case.json"
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = recorder.main(["record", "--db", str(self.db), "acme", "widget", "9001", "1",
                                  "--case-id", "2", "--offline", "--output", str(out)])
        self.assertEqual(code, 0, stderr.getvalue())
        self.assertEqual(json.loads(out.read_text())["case_id"], "2")
        with redirect_stdout(io.StringIO()), redirect_stderr(stderr):
            self.assertEqual(recorder.main(["record", "--db", str(self.db), "acme", "widget", "9001", "1",
                                            "--case-id", "2", "--offline", "--output", str(out)]), 2)


if __name__ == "__main__":
    unittest.main()
