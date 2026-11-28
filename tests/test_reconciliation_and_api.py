from __future__ import annotations

import hashlib
import hmac
import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path

from traceroot.core import grant_user_role, ingest_fixture, register_repository
from traceroot.github import InstallationRevokedError, RateLimitError, Response
from traceroot.server import create_user_token, create_webhook_server
from traceroot.webhook import accept_webhook, reconcile_repository, work_once


class FakeBackfillClient:
    def __init__(self, token: str) -> None:
        self.token = token

    def list_completed_runs(self, owner: str, repo: str, *, per_page: int = 30, page: int = 1) -> list[dict]:
        if page == 1:
            return [
                {"id": 7001, "run_attempt": 1, "repository": {"id": 42}},
                {"id": 7002, "run_attempt": 1, "repository": {"id": 42}},
            ]
        if page == 2:
            return [
                {"id": 7003, "run_attempt": 1, "repository": {"id": 42}},
            ]
        return []


class RateLimitClient:
    def __init__(self, token: str) -> None:
        pass

    def collect_attempt(self, owner: str, repo: str, run_id: int, attempt: int) -> dict:
        raise RateLimitError("rate limited", retry_after=120)


class RevokedClient:
    def __init__(self, token: str) -> None:
        pass

    def collect_attempt(self, owner: str, repo: str, run_id: int, attempt: int) -> dict:
        raise InstallationRevokedError("revoked")


class ReconciliationAndApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "api.sqlite3"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_reconcile_rate_limit_and_revocation(self) -> None:
        register_repository(self.db, 42, "acme", "widget", installation_id="99")
        res = reconcile_repository(self.db, "acme", "widget", "tok",
                                   client_factory=FakeBackfillClient, per_page=2, max_pages=5)
        self.assertEqual(res["pages_scanned"], 2)
        self.assertEqual(res["queued"], 3)
        self.assertFalse(res["truncated"])

        rl = work_once(self.db, "tok", client_factory=RateLimitClient)
        self.assertEqual(rl["status"], "RATE_LIMITED")
        self.assertEqual(rl["retry_after"], 120)

        # Second queued item hits revocation
        rev = work_once(self.db, "tok", client_factory=RevokedClient)
        self.assertEqual(rev["status"], "INSTALLATION_REVOKED")

        # Subsequent work_once skips revoked repository
        self.assertEqual(work_once(self.db, "tok", client_factory=RevokedClient)["status"], "IDLE")

    def test_installation_revocation_webhook(self) -> None:
        register_repository(self.db, 42, "acme", "widget", installation_id="99")
        body = json.dumps({"action": "deleted", "installation": {"id": 99}}).encode()
        sig = "sha256=" + hmac.new(b"sec", body, hashlib.sha256).hexdigest()
        out = accept_webhook(self.db, body, sig, "deliv-inst-1", "installation", "sec")
        self.assertEqual(out["status"], "INSTALLATION_REVOKED")

    def test_rbac_and_minimal_api_endpoints(self) -> None:
        repo = register_repository(self.db, 42, "acme", "widget")
        ingest_fixture(self.db, {
            "repository_id": 42,
            "github_run_id": 9001,
            "attempt_number": 1,
            "conclusion": "failure",
            "jobs": [{
                "github_job_id": 1001,
                "name": "test",
                "conclusion": "failure",
                "log": "FAILED tests/test_api.py::test_api - AssertionError\n",
            }],
        })
        grant_user_role(self.db, 10, repo["repository_uuid"], "READER")
        grant_user_role(self.db, 20, repo["repository_uuid"], "MAINTAINER")
        create_user_token(self.db, 10, "reader-tok")
        create_user_token(self.db, 20, "maint-tok")
        create_user_token(self.db, 30, "outsider-tok")

        with closing(sqlite3.connect(self.db)) as conn:
            att_uuid = conn.execute("SELECT attempt_uuid FROM run_attempt").fetchone()[0]

        server = create_webhook_server(self.db, "sec", port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)

            # Healthz
            client.request("GET", "/healthz")
            self.assertEqual(client.getresponse().status, 200)

            # Outsider gets tenant-neutral 404
            client.request("GET", f"/api/v1/attempts/{att_uuid}",
                           headers={"Authorization": "Bearer outsider-tok"})
            self.assertEqual(client.getresponse().status, 404)

            # Reader can read attempt and report, but gets 403 on maintainer mutation
            client.request("GET", f"/api/v1/attempts/{att_uuid}/report",
                           headers={"Authorization": "Bearer reader-tok"})
            self.assertEqual(client.getresponse().status, 200)

            client.request("POST", f"/api/v1/attempts/{att_uuid}/analyses",
                           body=b'{"reason":"MANUAL_REQUEST"}',
                           headers={"Authorization": "Bearer reader-tok",
                                    "Idempotency-Key": "k1", "Content-Length": "27"})
            self.assertEqual(client.getresponse().status, 403)

            # Maintainer gets 202 then 200 on idempotent replay, 409 on conflict
            client.request("POST", f"/api/v1/attempts/{att_uuid}/analyses",
                           body=b'{"reason":"MANUAL_REQUEST"}',
                           headers={"Authorization": "Bearer maint-tok",
                                    "Idempotency-Key": "k1", "Content-Length": "27"})
            self.assertEqual(client.getresponse().status, 202)

            client.request("POST", f"/api/v1/attempts/{att_uuid}/analyses",
                           body=b'{"reason":"MANUAL_REQUEST"}',
                           headers={"Authorization": "Bearer maint-tok",
                                    "Idempotency-Key": "k1", "Content-Length": "27"})
            self.assertEqual(client.getresponse().status, 200)

            client.request("POST", f"/api/v1/attempts/{att_uuid}/analyses",
                           body=b'{"reason":"OTHER"}',
                           headers={"Authorization": "Bearer maint-tok",
                                    "Idempotency-Key": "k1", "Content-Length": "18"})
            self.assertEqual(client.getresponse().status, 409)
            client.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
