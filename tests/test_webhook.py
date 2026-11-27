from __future__ import annotations

import hashlib
import hmac
import json
import http.client
import tempfile
import threading
import unittest
from pathlib import Path

from traceroot.core import InputError, get_report
from traceroot.webhook import accept_webhook, work_once
from traceroot.server import create_webhook_server


BODY = json.dumps({
    "action": "completed",
    "repository": {"id": 42, "owner": {"login": "acme"}, "name": "widget"},
    "workflow_run": {"id": 9001, "run_attempt": 1},
}).encode()
SIGNATURE = "sha256=" + hmac.new(b"test-secret", BODY, hashlib.sha256).hexdigest()


class FakeClient:
    def __init__(self, token):
        assert token == "installation-token"

    def collect_attempt(self, owner, repo, run_id, attempt):
        assert (owner, repo, run_id, attempt) == ("acme", "widget", 9001, 1)
        return {"repository_id": 42, "github_run_id": run_id, "attempt_number": attempt,
                "conclusion": "failure", "jobs": [{"github_job_id": 1001, "name": "test",
                "conclusion": "failure", "log": "FAILED tests/test_api.py::test_api - AssertionError\n"}]}


class WebhookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "webhook.sqlite3"

    def tearDown(self):
        self.temp.cleanup()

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
