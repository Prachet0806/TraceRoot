"""Phase 2 live-collection readiness: fake transports only, no network."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import importlib.util
import io
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from traceroot.app_auth import (AppAuthenticationError, InstallationTokenProvider,
                                InstallationUnavailableError)
from traceroot.core import (delete_evidence, get_report, grant_user_role, ingest_fixture,
                            register_repository)
from traceroot.github import (CredentialsRejectedError, GitHubClient, GitHubError,
                              InstallationRevokedError, LogUnavailableError, RateLimitError,
                              Response, ResponseLimitError)
from traceroot.server import create_user_token, create_webhook_server, vacuum_database
from traceroot.webhook import (MAX_ATTEMPTS, accept_webhook, reconcile_repository,
                               run_work_loop, work_once)

ROOT = Path(__file__).resolve().parent.parent
SECRET = "phase2-test-secret"
TOKEN = "fake-installation-token-value"
FAIL_LOG = "FAILED tests/test_api.py::test_api - AssertionError: assert 1 == 2\n"


def signed(payload: dict) -> tuple[bytes, str]:
    body = json.dumps(payload).encode()
    return body, "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def run_payload(run_id: int = 9001, attempt: int = 1, installation: int | None = 99,
                repository_id: int = 42, workflow_id: int = 7) -> dict:
    payload = {"action": "completed",
               "repository": {"id": repository_id, "owner": {"login": "acme"}, "name": "widget"},
               "workflow_run": {"id": run_id, "run_attempt": attempt, "workflow_id": workflow_id}}
    if installation is not None:
        payload["installation"] = {"id": installation}
    return payload


def fixture(run_id: int = 9001, attempt: int = 1) -> dict:
    return {"repository_id": 42, "github_run_id": run_id, "attempt_number": attempt, "workflow_id": 7,
            "conclusion": "failure", "jobs": [{"github_job_id": 1000 + attempt, "name": "test",
                                               "conclusion": "failure", "log": FAIL_LOG}]}


class FixtureClient:
    def __init__(self, token: str) -> None:
        self.token = token

    def collect_attempt(self, owner, repo, run_id, attempt):
        return fixture(run_id, attempt)


def raising_client(exc: Exception):
    class Client:
        def __init__(self, token: str) -> None:
            pass

        def collect_attempt(self, owner, repo, run_id, attempt):
            raise exc
    return Client


class RoutedTransport:
    """Fake GitHub transport keyed by URL suffix; records URL and headers."""

    def __init__(self, routes: dict[str, Response]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, dict]] = []

    def request(self, url, headers, limit):
        self.calls.append((url, dict(headers)))
        for suffix, response in self.routes.items():
            if url.endswith(suffix) or suffix in url:
                if len(response.body) > limit:
                    raise ResponseLimitError("GitHub response exceeds configured limit")
                return response
        raise AssertionError(f"unexpected URL {url}")


def jobs_page(ids: list[int], name: str = "test", conclusion: str = "success") -> bytes:
    return json.dumps({"jobs": [{"id": job_id, "run_id": 9001, "run_attempt": 1, "name": name,
                                 "status": "completed", "conclusion": conclusion}
                                for job_id in ids]}).encode()


def base_routes(jobs_body: bytes) -> dict[str, Response]:
    return {
        "/repos/acme/widget/actions/runs/9001/attempts/1/jobs?per_page=100&page=1": Response(200, jobs_body, {}),
        "/repos/acme/widget/actions/runs/9001/attempts/1": Response(200, json.dumps({
            "id": 9001, "run_attempt": 1, "workflow_id": 7, "conclusion": "failure", "status": "completed",
            "repository": {"id": 42}, "head_sha": "a" * 40, "updated_at": "2026-12-01T00:00:00Z"}).encode(), {}),
        "/repos/acme/widget/actions/runs/9001": Response(200, json.dumps({
            "id": 9001, "run_attempt": 1, "workflow_id": 7, "conclusion": "failure",
            "repository": {"id": 42}}).encode(), {}),
        "/repos/acme/widget": Response(200, b'{"id":42}', {}),
    }


class CollectorErrorTests(unittest.TestCase):
    def client_for_log(self, log_response: Response, download: Response | None = None) -> tuple[GitHubClient, RoutedTransport]:
        routes = base_routes(jobs_page([1001], conclusion="failure"))
        routes = {"/actions/jobs/1001/logs": log_response, **routes}
        if download is not None:
            routes = {"/signed-log": download, **routes}
        transport = RoutedTransport(routes)
        return GitHubClient(TOKEN, transport), transport

    def test_401_is_credentials_rejected_not_plain_revocation(self):
        transport = RoutedTransport({"/repos/acme/widget": Response(401, b'{"message":"Bad credentials"}', {})})
        with self.assertRaises(CredentialsRejectedError) as ctx:
            GitHubClient(TOKEN, transport).collect_attempt("acme", "widget", 9001, 1)
        self.assertIsInstance(ctx.exception, InstallationRevokedError)  # benchmark callers still stop
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_403_suspended_installation_is_revocation(self):
        body = b'{"message":"This installation has been suspended"}'
        transport = RoutedTransport({"/repos/acme/widget": Response(403, body, {})})
        with self.assertRaises(InstallationRevokedError) as ctx:
            GitHubClient(TOKEN, transport).collect_attempt("acme", "widget", 9001, 1)
        self.assertNotIsInstance(ctx.exception, CredentialsRejectedError)

    def test_rate_limit_uses_reset_header_and_retry_after(self):
        reset = str(int(time.time()) + 300)
        transport = RoutedTransport({"/repos/acme/widget": Response(
            403, b'{"message":"API rate limit exceeded"}',
            {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset})})
        with self.assertRaises(RateLimitError) as ctx:
            GitHubClient(TOKEN, transport).collect_attempt("acme", "widget", 9001, 1)
        self.assertTrue(290 <= ctx.exception.retry_after <= 302)
        transport = RoutedTransport({"/repos/acme/widget": Response(429, b"", {"Retry-After": "17"})})
        with self.assertRaises(RateLimitError) as ctx:
            GitHubClient(TOKEN, transport).collect_attempt("acme", "widget", 9001, 1)
        self.assertEqual(ctx.exception.retry_after, 17)
        transport = RoutedTransport({"/repos/acme/widget": Response(
            403, b'{"message":"You have exceeded a secondary rate limit"}', {})})
        with self.assertRaises(RateLimitError):
            GitHubClient(TOKEN, transport).collect_attempt("acme", "widget", 9001, 1)

    def test_missing_expired_oversized_and_malformed_logs_are_typed(self):
        def job_for(log_response, download=None):
            client, transport = self.client_for_log(log_response, download)
            attempt = client.collect_attempt("acme", "widget", 9001, 1)
            return attempt["jobs"][0], transport

        for status in (404, 410):
            job, _ = job_for(Response(status, b"", {}))
            self.assertEqual((job["log"], job["log_status"]), ("", "UNAVAILABLE"))
            self.assertIn(str(status), job["log_unavailable_reason"])
        redirect = Response(302, b"", {"Location": "https://pipelines.actions.githubusercontent.com/signed-log"})
        job, _ = job_for(redirect, Response(410, b"", {}))
        self.assertEqual(job["log_status"], "UNAVAILABLE")
        job, _ = job_for(redirect, Response(200, b"x" * 2_000_001, {}))
        self.assertEqual(job["log_status"], "UNAVAILABLE")
        job, transport = job_for(redirect, Response(200, b"\xff\xfe\x00bad", {}))
        self.assertEqual(job["log_status"], "UNAVAILABLE")
        self.assertNotIn(TOKEN, json.dumps(job))
        # Transient download errors still raise so the worker retries.
        client, _ = self.client_for_log(redirect, Response(503, b"", {}))
        with self.assertRaises(GitHubError):
            client.collect_attempt("acme", "widget", 9001, 1)
        download_headers = [headers for url, headers in transport.calls if url.endswith("/signed-log")]
        self.assertTrue(download_headers)
        self.assertTrue(all("Authorization" not in headers for headers in download_headers))
        api_headers = [headers for url, headers in transport.calls if "api.github.com" in url]
        self.assertTrue(all(headers.get("Authorization") == "Bearer " + TOKEN for headers in api_headers))

    def test_redirect_to_non_https_or_credentialed_url_rejected(self):
        for location in ("http://pipelines.actions.githubusercontent.com/signed-log",
                         "https://user:pw@pipelines.actions.githubusercontent.com/signed-log",
                         "https://githubusercontent.com.evil.example/signed-log"):
            client, transport = self.client_for_log(Response(302, b"", {"Location": location}),
                                                    Response(200, FAIL_LOG.encode(), {}))
            with self.assertRaises(GitHubError):
                client.collect_attempt("acme", "widget", 9001, 1)
            self.assertFalse(any(url.endswith("/signed-log") for url, _ in transport.calls))

    def test_paginated_jobs_and_matrix_legs_keep_distinct_ids(self):
        page1 = jobs_page(list(range(2000, 2100)), name="matrix-leg")
        page2 = jobs_page([2100], name="matrix-leg")
        routes = base_routes(page1)
        routes = {"/attempts/1/jobs?per_page=100&page=2": Response(200, page2, {}), **routes}
        result = GitHubClient(TOKEN, RoutedTransport(routes)).collect_attempt("acme", "widget", 9001, 1)
        ids = [job["github_job_id"] for job in result["jobs"]]
        self.assertEqual(len(ids), 101)
        self.assertEqual(len(set(ids)), 101)
        self.assertEqual({job["name"] for job in result["jobs"]}, {"matrix-leg"})

    def test_job_from_other_run_is_rejected(self):
        body = json.dumps({"jobs": [{"id": 1, "run_id": 1234, "name": "x", "status": "completed",
                                     "conclusion": "success"}]}).encode()
        with self.assertRaises(GitHubError):
            GitHubClient(TOKEN, RoutedTransport(base_routes(body))).collect_attempt("acme", "widget", 9001, 1)

    def test_attempt_metadata_is_identity_only(self):
        transport = RoutedTransport(base_routes(jobs_page([1001, 1002], conclusion="failure")))
        meta = GitHubClient(TOKEN, transport).get_attempt_metadata("acme", "widget", 9001, 1)
        self.assertEqual((meta["repository_id"], meta["github_run_id"], meta["attempt_number"]), (42, 9001, 1))
        self.assertEqual([job["github_job_id"] for job in meta["jobs"]], [1001, 1002])
        self.assertFalse(any("/logs" in url for url, _ in transport.calls))


class FakeHTTPResponse(io.BytesIO):
    def __init__(self, status: int, body: bytes) -> None:
        super().__init__(body)
        self.status = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FakeOpener:
    def __init__(self, outcomes: list) -> None:
        self.outcomes = outcomes
        self.requests = []

    def open(self, request, timeout=None):
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def token_body(token: str, seconds: int = 3600) -> bytes:
    expiry = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + seconds))
    return json.dumps({"token": token, "expires_at": expiry}).encode()


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://api.github.com/app/installations/5/access_tokens",
                                  code, "error", {}, io.BytesIO(b"{}"))


class AppAuthTests(unittest.TestCase):
    def provider(self, opener: FakeOpener) -> InstallationTokenProvider:
        provider = InstallationTokenProvider("123", "5", "unused.pem", opener=opener)
        patcher = patch.object(InstallationTokenProvider, "_app_jwt", return_value="header.payload.sig")
        patcher.start()
        self.addCleanup(patcher.stop)
        return provider

    def test_token_cached_and_invalidate_forces_remint(self):
        opener = FakeOpener([FakeHTTPResponse(201, token_body("first-token-value")),
                             FakeHTTPResponse(201, token_body("second-token-value"))])
        provider = self.provider(opener)
        self.assertEqual(provider.get(), "first-token-value")
        self.assertEqual(provider.get(), "first-token-value")
        self.assertEqual(len(opener.requests), 1)
        provider.invalidate()
        self.assertEqual(provider.get(), "second-token-value")
        self.assertTrue(opener.requests[0].full_url.endswith("/app/installations/5/access_tokens"))

    def test_near_expiry_token_is_rotated(self):
        opener = FakeOpener([FakeHTTPResponse(201, token_body("short-lived-value", 200))])
        with self.assertRaises(AppAuthenticationError):
            self.provider(opener).get()

    def test_refused_mint_is_installation_unavailable(self):
        for code in (403, 404):
            with self.assertRaises(InstallationUnavailableError):
                self.provider(FakeOpener([http_error(code)])).get()
        with self.assertRaises(AppAuthenticationError) as ctx:
            self.provider(FakeOpener([http_error(500)])).get()
        self.assertNotIsInstance(ctx.exception, InstallationUnavailableError)


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"TRACEROOT_ALLOWED_WORKFLOW_IDS": "7"})
        self.env.start()
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "phase2.sqlite3"
        self.repo = register_repository(self.db, 42, "acme", "widget", installation_id="99")

    def tearDown(self):
        self.temp.cleanup()
        self.env.stop()

    def query(self, sql: str, params=()):
        with closing(sqlite3.connect(self.db)) as conn:
            return conn.execute(sql, params).fetchall()

    def accept(self, payload: dict, delivery: str, event: str = "workflow_run") -> dict:
        body, signature = signed(payload)
        return accept_webhook(self.db, body, signature, delivery, event, SECRET)

    def test_installation_identity_is_checked(self):
        self.assertEqual(self.accept(run_payload(installation=100), "d-wrong")["status"], "IGNORED_INSTALLATION")
        self.assertEqual(self.accept(run_payload(installation=None), "d-none")["status"], "IGNORED_INSTALLATION")
        self.assertEqual(self.accept(run_payload(), "d-ok")["status"], "QUEUED")
        self.assertEqual(self.query("SELECT COUNT(*) FROM work_item")[0][0], 1)

    def test_duplicate_and_redelivery_return_same_logical_work(self):
        first = self.accept(run_payload(), "guid-1")
        duplicate = self.accept(run_payload(), "guid-1")
        self.assertEqual(duplicate["status"], "DUPLICATE_DELIVERY")
        self.assertEqual(duplicate["work_id"], first["work_id"])
        other_guid = self.accept(run_payload(), "guid-2")
        self.assertEqual(other_guid["work_id"], first["work_id"])
        rerun = self.accept(run_payload(attempt=2), "guid-3")
        self.assertNotEqual(rerun["work_id"], first["work_id"])
        self.assertEqual(work_once(self.db, TOKEN, FixtureClient)["status"], "COMPLETED")
        self.assertEqual(work_once(self.db, TOKEN, FixtureClient)["status"], "COMPLETED")
        self.assertEqual(self.query("SELECT COUNT(*) FROM run_attempt")[0][0], 2)
        self.assertEqual(self.query("SELECT COUNT(DISTINCT github_job_id) FROM job_execution")[0][0], 2)
        after = self.accept(run_payload(), "guid-1")
        self.assertEqual(after["work_status"], "COMPLETED")

    def test_http_endpoint_commits_before_2xx(self):
        server = create_webhook_server(self.db, SECRET, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        body, signature = signed(run_payload())
        try:
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            client.request("POST", "/api/v1/webhooks/github", body, {
                "X-GitHub-Event": "workflow_run", "X-GitHub-Delivery": "http-guid",
                "X-Hub-Signature-256": signature})
            response = client.getresponse()
            payload = json.loads(response.read())
            self.assertEqual(response.status, 202)
            rows = self.query("SELECT id, status FROM work_item")
            self.assertEqual(rows, [(payload["work_id"], "PENDING")])
            client.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_installation_suspend_and_repository_removal_revoke(self):
        grant_user_role(self.db, 10, self.repo["repository_uuid"], "READER")
        self.accept(run_payload(), "pending-1")
        out = self.accept({"action": "removed", "installation": {"id": 99},
                           "repositories_removed": [{"id": 42}]}, "inst-repo-1",
                          "installation_repositories")
        self.assertEqual(out["status"], "REPOSITORIES_REVOKED")
        self.assertEqual(out["repositories_revoked"], [42])
        self.assertEqual(self.query("SELECT status, last_error FROM work_item"),
                         [("FAILED", "INSTALLATION_REVOKED")])
        self.assertEqual(self.query("SELECT COUNT(*) FROM user_role")[0][0], 0)
        self.assertEqual(self.query("""SELECT COUNT(*) FROM audit_event
            WHERE event_type='INSTALLATION_REVOKED'""")[0][0], 1)
        self.assertEqual(self.accept(run_payload(run_id=9002), "after-revoke")["status"], "IGNORED_REPOSITORY")
        self.assertEqual(work_once(self.db, TOKEN, FixtureClient)["status"], "IDLE")
        # Unsuspend / re-add never silently re-activates the repository.
        self.assertEqual(self.accept({"action": "unsuspend", "installation": {"id": 99}}, "unsuspend",
                                     "installation")["status"], "IGNORED_ACTION")
        self.assertEqual(self.query("SELECT installation_status FROM repository"), [("REVOKED",)])

    def test_suspend_event_revokes_whole_installation(self):
        register_repository(self.db, 43, "acme", "other", installation_id="99")
        register_repository(self.db, 44, "acme", "third", installation_id="100")
        out = self.accept({"action": "suspend", "installation": {"id": 99}}, "suspend-1", "installation")
        self.assertEqual(sorted(out["repositories_revoked"]), [42, 43])
        self.assertEqual(self.query("""SELECT github_repo_id FROM repository
            WHERE installation_status='ACTIVE'"""), [(44,)])

    def test_expired_token_requeues_without_revoking(self):
        grant_user_role(self.db, 10, self.repo["repository_uuid"], "READER")
        self.accept(run_payload(), "creds-1")
        rejected = work_once(self.db, TOKEN, raising_client(CredentialsRejectedError("401")))
        self.assertEqual(rejected["status"], "CREDENTIALS_REJECTED")
        self.assertEqual(self.query("SELECT installation_status FROM repository"), [("ACTIVE",)])
        self.assertEqual(self.query("SELECT COUNT(*) FROM user_role")[0][0], 1)
        for _ in range(MAX_ATTEMPTS - 1):
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("UPDATE work_item SET not_before=0")
            last = work_once(self.db, TOKEN, raising_client(CredentialsRejectedError("401")))
        self.assertEqual(last["status"], "FAILED")
        self.assertEqual(self.query("SELECT status, last_error FROM work_item"),
                         [("FAILED", "GITHUB_CREDENTIALS_REJECTED")])

    def test_crash_after_claim_and_after_commit_converge(self):
        self.accept(run_payload(), "crash-1")
        # Crash after claim: lease left behind, expires, item is reclaimed.
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE work_item SET status='IN_PROGRESS', attempts=1, lease_until=?",
                         (int(time.time()) - 1,))
        first = work_once(self.db, TOKEN, FixtureClient)
        self.assertEqual(first["status"], "COMPLETED")
        # Crash after evidence commit but before COMPLETED: replay returns the same report.
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE work_item SET status='IN_PROGRESS', lease_until=?", (int(time.time()) - 1,))
        second = work_once(self.db, TOKEN, FixtureClient)
        self.assertEqual(second["status"], "COMPLETED")
        self.assertEqual(second["diagnosis_id"], first["diagnosis_id"])
        self.assertEqual(self.query("SELECT COUNT(*) FROM diagnosis")[0][0], 1)
        self.assertEqual(self.query("SELECT COUNT(*) FROM work_item WHERE lease_until IS NOT NULL")[0][0], 0)

    def test_missing_log_publishes_inconclusive_report_with_the_gap(self):
        self.accept(run_payload(), "missing-log")

        class MissingLogClient(FixtureClient):
            def collect_attempt(self, owner, repo, run_id, attempt):
                value = fixture(run_id, attempt)
                value["jobs"][0].update(log="", log_status="UNAVAILABLE",
                                        log_unavailable_reason="Job log unavailable: HTTP 410")
                return value

        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE work_item SET not_before=0")
        self.assertEqual(work_once(self.db, TOKEN, MissingLogClient)["status"], "COMPLETED")
        report = get_report(self.db, 42, 9001, 1)
        self.assertEqual(report["disposition"], "INCONCLUSIVE")
        self.assertEqual(report["evidence_completeness"], "MISSING")
        self.assertEqual(report["jobs"][0]["log_availability"], "MISSING")
        self.assertEqual(report["groups"], [])
        self.assertTrue(any("HTTP 410" in limit for limit in report["limitations"]))
        self.assertEqual(self.query("SELECT availability FROM evidence_version"), [("MISSING",)])

    def test_transient_collection_error_is_bounded_and_publishes_nothing(self):
        self.accept(run_payload(), "transient")
        client = raising_client(GitHubError("Log download returned HTTP 503"))
        statuses = []
        for _ in range(MAX_ATTEMPTS):
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("UPDATE work_item SET not_before=0")
            statuses.append(work_once(self.db, TOKEN, client)["status"])
        self.assertEqual(statuses[-1], "FAILED")
        self.assertEqual(self.query("SELECT COUNT(*) FROM diagnosis")[0][0], 0)

    def test_reconcile_rearms_transient_failure_but_not_revocation(self):
        self.accept(run_payload(run_id=7001), "rec-1")
        self.accept(run_payload(run_id=7002), "rec-2")
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE work_item SET status='FAILED', attempts=3, last_error='GitHubError' WHERE github_run_id=7001")
            conn.execute("UPDATE work_item SET status='FAILED', last_error='INSTALLATION_REVOKED' WHERE github_run_id=7002")

        class Lister:
            def __init__(self, token):
                pass

            def list_completed_runs(self, owner, repo, *, per_page=30, page=1):
                if page > 1:
                    return []
                return [{"id": run_id, "run_attempt": 1, "workflow_id": 7, "repository": {"id": 42}}
                        for run_id in (7001, 7002, 7003)]

        result = reconcile_repository(self.db, "acme", "widget", TOKEN, client_factory=Lister)
        self.assertEqual((result["queued"], result["rearmed"]), (1, 1))
        self.assertEqual(dict(self.query("SELECT github_run_id, status FROM work_item")),
                         {7001: "PENDING", 7002: "FAILED", 7003: "PENDING"})

    def test_work_loop_rotates_token_and_observes_revocation(self):
        self.accept(run_payload(), "loop-1")
        events: list[dict] = []
        invalidations: list[int] = []
        tokens = iter(["expired-token-1", "fresh-token-2"])

        class Client:
            def __init__(self, token):
                self.token = token

            def collect_attempt(self, owner, repo, run_id, attempt):
                if self.token == "expired-token-1":
                    raise CredentialsRejectedError("401")
                return fixture(run_id, attempt)

        def source():
            return next(tokens)

        def no_wait_sleep(_seconds):
            with closing(sqlite3.connect(self.db)) as conn, conn:
                conn.execute("UPDATE work_item SET not_before=0 WHERE status='PENDING'")

        run_work_loop(self.db, token_source=source, invalidate_token=lambda: invalidations.append(1),
                      client_factory=Client, emit=events.append, sleep=no_wait_sleep, max_iterations=2)
        self.assertEqual([event["status"] for event in events], ["CREDENTIALS_REJECTED", "COMPLETED"])
        self.assertEqual(invalidations, [1])

        # A refused token mint is observed revocation for the configured installation.
        self.accept(run_payload(run_id=9100), "loop-2")
        events.clear()

        def refused():
            raise InstallationUnavailableError("GitHub refused an installation token: HTTP 404")

        run_work_loop(self.db, token_source=refused, installation_id="99", emit=events.append,
                      sleep=lambda _s: None, max_iterations=1)
        self.assertEqual(events[0]["status"], "INSTALLATION_UNAVAILABLE")
        self.assertEqual(events[0]["repositories_revoked"], [42])
        self.assertEqual(self.query("SELECT status FROM work_item WHERE github_run_id=9100"), [("FAILED",)])

    def test_work_loop_survives_token_errors_and_reconciles_on_interval(self):
        events: list[dict] = []
        calls = iter([AppAuthenticationError("GitHub installation-token request failed: HTTP 500"),
                      "token-a", "token-b"])

        def source():
            value = next(calls)
            if isinstance(value, Exception):
                raise value
            return value

        class Lister(FixtureClient):
            def list_completed_runs(self, owner, repo, *, per_page=30, page=1):
                return [{"id": 8001, "run_attempt": 1, "workflow_id": 7, "repository": {"id": 42}}] if page == 1 else []

        sleeps: list[float] = []
        run_work_loop(self.db, token_source=source, reconcile_interval=900, client_factory=Lister,
                      emit=events.append, sleep=sleeps.append, max_iterations=3)
        statuses = [event["status"] for event in events]
        self.assertEqual(statuses[0], "TOKEN_UNAVAILABLE")
        self.assertIn("RECONCILED", statuses)
        self.assertEqual(statuses.count("RECONCILED"), 1)  # interval not yet elapsed on iteration 3
        self.assertIn("COMPLETED", statuses)
        self.assertGreaterEqual(sleeps[0], 5)


class OperationsTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"TRACEROOT_ALLOWED_WORKFLOW_IDS": "7"})
        self.env.start()
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "ops.sqlite3"
        register_repository(self.db, 42, "acme", "widget", installation_id="99")

    def tearDown(self):
        self.temp.cleanup()
        self.env.stop()

    def test_deleted_evidence_leaves_no_text_in_file_after_vacuum(self):
        marker = "QZXPHASETWOMARKER"
        log = f"FAILED tests/test_api.py::test_api - AssertionError: {marker}\n"
        report = ingest_fixture(self.db, {**fixture(), "jobs": [{"github_job_id": 1001, "name": "test",
                                          "conclusion": "failure", "log": log}]}, authenticated_source=True)
        evidence_id = report["groups"][0]["observations"][0]["citation"]["evidence_version_id"]
        delete_evidence(self.db, evidence_id, "PRIVACY_REQUEST")
        self.assertTrue(vacuum_database(self.db))
        self.assertNotIn(marker.encode(), self.db.read_bytes())
        self.assertIn(evidence_id, get_report(self.db, 42, 9001, 1)["invalidated_evidence_ids"])

    def test_restored_snapshot_returns_same_report(self):
        report = ingest_fixture(self.db, fixture(), authenticated_source=True)
        spec = importlib.util.spec_from_file_location("pilot_snapshot", ROOT / "scripts" / "pilot_snapshot.py")
        snapshot = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(snapshot)
        backup = Path(self.temp.name) / "backup.sqlite3"
        restored = Path(self.temp.name) / "restored.sqlite3"
        snapshot.copy_database(self.db, backup)
        snapshot.copy_database(backup, restored)
        again = get_report(restored, 42, 9001, 1)
        self.assertEqual((again["diagnosis_id"], again["snapshot_hash"]),
                         (report["diagnosis_id"], report["snapshot_hash"]))

    def test_alert_check_queue_lag_uses_existing_columns(self):
        spec = importlib.util.spec_from_file_location("alert_check", ROOT / "scripts" / "alert_check.py")
        alert = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(alert)
        body, signature = signed(run_payload())
        accept_webhook(self.db, body, signature, "alert-1", "workflow_run", SECRET)
        healthy = alert._check_queue_lag(str(self.db), 15)
        self.assertTrue(healthy["ok"], healthy)
        self.assertEqual(healthy["pending_total"], 1)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE work_item SET not_before=?", (int(time.time()) - 3600,))
        stale = alert._check_queue_lag(str(self.db), 15)
        self.assertFalse(stale["ok"])
        self.assertEqual(stale["stale_items"], 1)
        with closing(sqlite3.connect(self.db)) as conn, conn:
            conn.execute("UPDATE work_item SET status='IN_PROGRESS', lease_until=?", (int(time.time()) - 3600,))
        self.assertEqual(alert._check_queue_lag(str(self.db), 15)["stuck_leases"], 1)

    def test_api_deletion_endpoint_vacuums(self):
        repo = register_repository(self.db, 42, "acme", "widget", installation_id="99")
        grant_user_role(self.db, 10, repo["repository_uuid"], "TENANT_ADMIN")
        create_user_token(self.db, 10, "admin-token-value")
        report = ingest_fixture(self.db, fixture(), authenticated_source=True)
        evidence_id = report["groups"][0]["observations"][0]["citation"]["evidence_version_id"]
        server = create_webhook_server(self.db, SECRET, port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            client.request("POST", f"/api/v1/evidence/{evidence_id}/delete", b"{}",
                           {"Authorization": "Bearer admin-token-value", "Content-Length": "2"})
            response = client.getresponse()
            payload = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertIn("vacuumed", payload)
            client.request("GET", f"/api/v1/attempts/x/report", headers={"Authorization": "Bearer admin-token-value"})
            client.getresponse().read()
            client.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()


class FaultInjectionTests(unittest.TestCase):
    def test_rate_limit_once_then_passthrough(self):
        from traceroot.faults import RateLimitOnceTransport, configured_client_factory
        inner = RoutedTransport(base_routes(jobs_page([1001])))
        client = GitHubClient(TOKEN, RateLimitOnceTransport(inner, 120))
        with self.assertRaises(RateLimitError) as ctx:
            client.collect_attempt("acme", "widget", 9001, 1)
        self.assertTrue(110 <= ctx.exception.retry_after <= 122)
        self.assertEqual(client.collect_attempt("acme", "widget", 9001, 1)["jobs"][0]["github_job_id"], 1001)
        self.assertEqual(configured_client_factory({})[1], None)
        self.assertEqual(configured_client_factory({"TRACEROOT_PHASE2_FAULT": "rate_limit_once:60"})[1],
                         "rate_limit_once:60")
        from traceroot.core import InputError
        with self.assertRaises(InputError):
            configured_client_factory({"TRACEROOT_PHASE2_FAULT": "drop_everything"})
