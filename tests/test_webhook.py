from __future__ import annotations

import hashlib
import hmac
import json
import os
import http.client
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from traceroot.core import InputError, get_report, register_repository
from traceroot.webhook import accept_webhook, work_once
from traceroot.server import create_webhook_server


BODY = json.dumps({
    "action": "completed",
    "repository": {"id": 42, "owner": {"login": "acme"}, "name": "widget"},
    "workflow_run": {"id": 9001, "run_attempt": 1, "workflow_id": 7},
}).encode()
SIGNATURE = "sha256=" + hmac.new(b"test-secret", BODY, hashlib.sha256).hexdigest()


class FakeClient:
    def __init__(self, token):
        assert token == "installation-token"

    def collect_attempt(self, owner, repo, run_id, attempt):
        assert (owner, repo, run_id, attempt) == ("acme", "widget", 9001, 1)
        return {"repository_id": 42, "github_run_id": run_id, "attempt_number": attempt, "workflow_id": 7,
                "conclusion": "failure", "jobs": [{"github_job_id": 1001, "name": "test",
                "conclusion": "failure", "log": "FAILED tests/test_api.py::test_api - AssertionError\n"}]}


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.env_patch = patch.dict(os.environ, {"TRACEROOT_ALLOWED_WORKFLOW_IDS": "7"})
        self.env_patch.start()
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "webhook.sqlite3"
        register_repository(self.db, 42, "acme", "widget")

    def tearDown(self):
        self.temp.cleanup()
        self.env_patch.stop()

    def test_signature_dedup_queue_and_work(self):
        with self.assertRaises(InputError):
            accept_webhook(self.db, BODY, "sha256=bad", "delivery-1", "workflow_run", "test-secret")
        queued = accept_webhook(self.db, BODY, SIGNATURE, "delivery-1", "workflow_run", "test-secret")
        self.assertEqual(queued["status"], "QUEUED")
        duplicate = accept_webhook(self.db, BODY, SIGNATURE, "delivery-1", "workflow_run", "test-secret")
        self.assertEqual(duplicate["status"], "DUPLICATE_DELIVERY")
        with self.assertRaises(InputError):
            work_once(self.db, "", FakeClient)
        done = work_once(self.db, "installation-token", FakeClient)
        self.assertEqual(done["status"], "COMPLETED")
        self.assertEqual(work_once(self.db, "installation-token", FakeClient)["status"], "IDLE")
        self.assertEqual(get_report(self.db, 42, 9001, 1)["diagnosis_id"], done["diagnosis_id"])

    def test_unregistered_repository_is_not_queued(self):
        other_body = BODY.replace(b'"id": 42', b'"id": 43')
        signature = "sha256=" + hmac.new(b"test-secret", other_body, hashlib.sha256).hexdigest()
        result = accept_webhook(self.db, other_body, signature, "delivery-other",
                                "workflow_run", "test-secret")
        self.assertEqual(result["status"], "IGNORED_REPOSITORY")
        self.assertEqual(work_once(self.db, "installation-token", FakeClient)["status"], "IDLE")

    def test_empty_workflow_allowlist_fails_closed(self):
        with patch.dict(os.environ, {"TRACEROOT_ALLOWED_WORKFLOW_IDS": ""}):
            result = accept_webhook(self.db, BODY, SIGNATURE, "no-allowlist",
                                    "workflow_run", "test-secret")
        self.assertEqual(result["status"], "IGNORED_WORKFLOW")

    def test_engineering_ingress_corpus(self):
        cases = json.loads((Path(__file__).parent.parent / "fixtures" / "engineering_cases.json").read_text())
        self.assertEqual(len(cases), 12)
        for case in cases:
            with self.subTest(case=case["name"]), tempfile.TemporaryDirectory() as tmp:
                db = Path(tmp) / "case.sqlite3"
                register_repository(db, 42, "acme", "widget")
                payload = json.loads(BODY)
                payload["action"] = case.get("action", "completed")
                payload["repository"]["id"] = case.get("repository_id", 42)
                payload["repository"]["owner"]["login"] = case.get("owner", "acme")
                payload["repository"]["name"] = case.get("repo", "widget")
                if case.get("omit_workflow_id"):
                    del payload["workflow_run"]["workflow_id"]
                else:
                    payload["workflow_run"]["workflow_id"] = case.get("workflow_id", 7)
                body = json.dumps(payload).encode()
                signature = "sha256=bad" if case.get("bad_signature") else (
                    "sha256=" + hmac.new(b"test-secret", body, hashlib.sha256).hexdigest())
                delivery_id = case["name"].replace("_", "-")
                if case["expected"] == "INVALID":
                    with self.assertRaises(InputError):
                        accept_webhook(db, body, signature, delivery_id,
                                       case.get("event", "workflow_run"), "test-secret")
                else:
                    result = accept_webhook(db, body, signature, delivery_id,
                                            case.get("event", "workflow_run"), "test-secret")
                    self.assertEqual(result["status"], case["expected"])

    def test_http_endpoint_rejects_bad_signature_and_accepts_valid(self):
        server = create_webhook_server(self.db, "test-secret", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            headers = {"X-GitHub-Event": "workflow_run", "X-GitHub-Delivery": "http-1",
                       "X-Hub-Signature-256": "sha256=bad"}
            client.request("POST", "/api/v1/webhooks/github", BODY, headers)
            self.assertEqual(client.getresponse().status, 401)
            headers["X-Hub-Signature-256"] = SIGNATURE
            client.request("POST", "/api/v1/webhooks/github", BODY, headers)
            self.assertEqual(client.getresponse().status, 202)
            client.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
