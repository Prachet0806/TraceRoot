"""Regression tests for the December 2026 repository audit."""

from __future__ import annotations

import hashlib
import hmac
import http.client
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from traceroot import cli, evidence, webhook
from traceroot.app_auth import AppAuthenticationError, InstallationTokenProvider, InstallationUnavailableError
from traceroot.core import (InputError, _connect, delete_evidence, expire_evidence, get_report, grant_user_role,
                            ingest_fixture, register_repository, set_repository_policy)
from traceroot.diagnosis import publish_diagnosis_revision
from traceroot.github import GitHubClient, GitHubError, UrlTransport
from traceroot.oauth import exchange_oauth_session
from traceroot.server import create_user_token, create_webhook_server, serve_webhooks

ROOT = Path(__file__).resolve().parent.parent
FAIL_LOG = "FAILED tests/test_a.py::test_b - ValueError: CUSTOMERDATA42"
RUFF = ["##[group]Run ruff format --check .", "##[endgroup]", "1 file would be reformatted",
        "##[error]Process completed with exit code 1."]
DEPLOY = ["##[group]Run ./deploy.sh", "##[endgroup]", "segfault", "##[error]Process completed with exit code 139."]


def stamped(second: float, lines: list[str]) -> str:
    return "".join(f"2026-12-10T00:00:{second + i / 100:05.2f}00000Z {line}\n" for i, line in enumerate(lines))


def step(number: int, conclusion: str, start: int, end: int) -> dict:
    return {"number": number, "name": f"step {number}", "conclusion": conclusion,
            "started_at": f"2026-12-10T00:00:{start:02d}Z", "completed_at": f"2026-12-10T00:00:{end:02d}Z"}


def job(job_id: int = 5, log: str = FAIL_LOG, conclusion: str = "failure", **extra) -> dict:
    return {"github_job_id": job_id, "name": f"job-{job_id}", "conclusion": conclusion, "log": log, **extra}


def attempt(*jobs: dict, run: int = 10, **extra) -> dict:
    return {"repository_id": 1, "github_run_id": run, "attempt_number": 1, "conclusion": "failure",
            "jobs": list(jobs), **extra}


class AuditCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "audit.sqlite3"
        self.repo = register_repository(self.db, 1, "o", "r", "55")["repository_uuid"]

    def query(self, sql: str, *params) -> list[tuple]:
        with closing(sqlite3.connect(self.db)) as conn, conn:
            return conn.execute(sql, params).fetchall()


class DiagnosisTests(AuditCase):
    def report(self, name: str, *jobs: dict) -> dict:
        return ingest_fixture(Path(self.temp.name) / name, attempt(*jobs))

    def test_step_allowed_to_fail_is_not_blamed(self):
        log = stamped(5, RUFF) + stamped(10, DEPLOY)
        timed = [step(1, "success", 5, 6), step(2, "failure", 10, 11)]
        same_second = stamped(5, RUFF) + stamped(5.5, DEPLOY)
        for name, text, steps in (
            ("timed", log, timed),
            ("no step data", log, []),
            ("shared second", same_second, [step(1, "success", 5, 5), step(2, "failure", 5, 6)]),
            ("action error", stamped(5, RUFF) + stamped(10, ["##[group]Run a/b@v1", "##[error]boom"]), []),
        ):
            with self.subTest(name):
                self.assertEqual(self.report(name, job(log=text, steps=steps))["disposition"], "INCONCLUSIVE")

    def test_real_failed_step_is_still_explained(self):
        for name, text, steps in (
            ("after tolerated failure", stamped(5, DEPLOY) + stamped(10, RUFF),
             [step(1, "success", 5, 6), step(2, "failure", 10, 11)]),
            ("alone", stamped(5, RUFF), [step(1, "failure", 5, 5)]),
            ("no step data", stamped(5, RUFF), []),
        ):
            with self.subTest(name):
                self.assertEqual(self.report(name, job(log=text, steps=steps))["claims"][0]["rule_id"],
                                 "ruff-format-check")

    def test_timed_out_job_counts_as_failed(self):
        report = self.report("two", job(5, stamped(5, RUFF)), job(6, "", "timed_out"))
        self.assertEqual(report["disposition"], "INCONCLUSIVE")
        lost = self.report("lost", job(6, "", "timed_out", log_status="UNAVAILABLE"))
        self.assertEqual(lost["evidence_completeness"], "MISSING")
        self.assertTrue(self.report("parsed", job(6, FAIL_LOG, "timed_out"))["groups"])

    def test_deletion_removes_text_from_every_claim(self):
        first = ingest_fixture(self.db, attempt(job()))
        publish_diagnosis_revision(self.db, 1, 10, 1)
        delete_evidence(self.db, first["groups"][0]["observations"][0]["citation"]["evidence_version_id"],
                        "SECRET_EXPOSURE")
        with closing(sqlite3.connect(self.db)) as conn:
            self.assertNotIn("CUSTOMERDATA42", "\n".join(conn.iterdump()))


class WorkerTests(AuditCase):
    def setUp(self) -> None:
        super().setUp()
        env = patch.dict(os.environ, {"TRACEROOT_ALLOWED_WORKFLOW_IDS": "3"})
        env.start()
        self.addCleanup(env.stop)

    def deliver(self, run: int, delivery: str) -> dict:
        body = json.dumps({"action": "completed", "installation": {"id": 55},
                           "repository": {"id": 1, "name": "r", "owner": {"login": "o"}},
                           "workflow_run": {"id": run, "run_attempt": 1, "workflow_id": 3}}).encode()
        signature = "sha256=" + hmac.new(b"s", body, hashlib.sha256).hexdigest()
        return webhook.accept_webhook(self.db, body, signature, delivery, "workflow_run", "s")

    def test_webhooks_are_accepted_during_github_calls(self):
        case = self

        class Client:
            def __init__(self, _token): ...

            def list_completed_runs(self, _owner, _repo, *, per_page, page):
                if page == 1:
                    return [{"id": 100 + i, "run_attempt": 1, "workflow_id": 3, "repository": {"id": 1}}
                            for i in range(per_page)]
                case.assertEqual(case.deliver(999, "during-scan")["status"], "QUEUED")
                return []

        self.assertEqual(webhook.reconcile_repository(self.db, "o", "r", "t", client_factory=Client)["queued"], 30)
        register_repository(self.db, 2, "o", "second")

        class OAuth:
            calls = 0

            def exchange_code(self, _code): return "t"
            def fetch_user(self, _token): return {"github_user_id": 7, "login": "u"}

            def fetch_repo_role(self, *_args):
                self.calls += 1
                case.assertEqual(case.deliver(1000 + self.calls, f"during-login-{self.calls}")["status"], "QUEUED")
                return "READER"

        self.assertEqual(len(exchange_oauth_session(self.db, OAuth(), "c")["repositories"]), 2)

    def test_crashing_item_is_abandoned_after_max_attempts(self):
        self.deliver(1, "crash")

        class Crash:
            def __init__(self, _token): ...
            def collect_attempt(self, *_args): raise RuntimeError("bug")

        for _ in range(webhook.MAX_ATTEMPTS):
            with self.assertRaises(RuntimeError):
                webhook.work_once(self.db, "t", Crash)
            self.query("UPDATE work_item SET lease_until=0")
        self.assertEqual(webhook.work_once(self.db, "t", Crash)["status"], "ABANDONED")
        self.assertEqual(self.query("SELECT status,last_error FROM work_item"), [("FAILED", "WORKER_CRASHED")])

    def test_dropped_connection_is_a_retryable_error(self):
        class Opener:
            def open(self, *_args, **_kwargs): raise http.client.IncompleteRead(b"")

        transport = UrlTransport()
        transport._opener = Opener()
        with self.assertRaises(GitHubError):
            transport.request("https://api.github.com/", {}, 10)
        provider = InstallationTokenProvider("1", "55", "unused", opener=Opener())
        with patch.object(provider, "_app_jwt", return_value="j"), self.assertRaises(AppAuthenticationError):
            provider.get()

    def test_rate_limited_mint_is_not_revocation(self):
        for headers, body in (({"Retry-After": "60"}, b"{}"),
                              ({}, b'{"message":"You have exceeded a secondary rate limit"}')):
            class Opener:
                def open(self, request, timeout):
                    raise urllib.error.HTTPError(request.full_url, 403, "no", headers, io.BytesIO(body))

            provider = InstallationTokenProvider("1", "55", "unused", opener=Opener())
            with patch.object(provider, "_app_jwt", return_value="j"), \
                    self.assertRaises(AppAuthenticationError) as caught:
                provider.get()
            self.assertNotIsInstance(caught.exception, InstallationUnavailableError)

    def test_reactivate_resumes_revoked_repository_and_its_work(self):
        self.deliver(1, "before")
        with closing(_connect(self.db)) as conn, conn:
            webhook.revoke_installation(conn, "55", actor="test", action="suspend")
        self.assertEqual(register_repository(self.db, 1, "o", "r")["installation_status"], "REVOKED")
        with patch("sys.stdout", io.StringIO()):
            self.assertEqual(cli.main(["--db", str(self.db), "register-repo", "1", "o", "r", "--reactivate"]), 0)
        self.assertEqual(self.query("SELECT installation_status FROM repository"), [("ACTIVE",)])
        self.assertEqual(self.query("SELECT status,attempts FROM work_item"), [("PENDING", 0)])

    def test_worker_expires_only_old_evidence(self):
        day, now = 86_400, int(time.time())
        ingest_fixture(self.db, attempt(job()))
        ingest_fixture(self.db, attempt(job(6), run=11))
        self.query("UPDATE evidence_version SET created_at=? WHERE job_id=(SELECT id FROM job_execution "
                   "WHERE github_job_id=5)", now - 31 * day)
        self.assertEqual(expire_evidence(self.db, now), 0)  # default is 90 days
        set_repository_policy(self.db, self.repo, retention_days=30)
        events: list[dict] = []
        webhook.run_work_loop(self.db, token_source=lambda: "t", emit=events.append, sleep=lambda _s: None,
                              max_iterations=2)
        self.assertEqual(events, [{"status": "EVIDENCE_EXPIRED", "count": 1, "vacuumed": True}])
        self.assertNotIn("CUSTOMERDATA42", json.dumps(get_report(self.db, 1, 10, 1)))
        self.assertIn("CUSTOMERDATA42", json.dumps(get_report(self.db, 1, 11, 1)))


class JobEvidenceTests(AuditCase):
    CLAIMS = {"repository_id": "1", "run_attempt": "1", "event_name": "push", "ref": "refs/heads/main"}

    def submit(self, run: int, check: int, kind: str, body: bytes) -> dict:
        claims = {**self.CLAIMS, "run_id": str(run), "check_run_id": str(check)}
        with patch.object(evidence, "verify_oidc_jwt", return_value=claims):
            return evidence.submit_job_evidence(self.db, "token", kind, body)

    def attest(self, run: int, check: int, sha: str) -> dict:
        return self.submit(run, check, "CHECKOUT_ATTESTATION", json.dumps(
            {"pre_test_sha": sha, "post_test_sha": sha, "workflow_sha": "f" * 40}).encode())

    def test_early_evidence_is_attached_and_enables_comparison(self):
        junit = b'<testsuite><testcase name="t"><failure>password: hunter2</failure></testcase></testsuite>'
        self.assertEqual(self.attest(10, 90, "a" * 40)["attribution"], "UNATTRIBUTED")
        self.assertEqual(self.submit(11, 91, "JUNIT", junit)["attribution"], "UNATTRIBUTED")
        self.attest(11, 91, "b" * 40)
        meta = {"event_type": "push", "branch": "main", "workflow_id": 3}
        ingest_fixture(self.db, attempt(job(5, "", "success", check_run_id=90, job_identity="t"), **meta))
        ingest_fixture(self.db, attempt(job(6, check_run_id=91, job_identity="t"), run=11, **meta))
        self.assertEqual(self.query("SELECT COUNT(*) FROM pending_job_evidence"), [(0,)])
        self.assertTrue(self.attest(10, 90, "a" * 40)["duplicate"])
        job_id = self.query("SELECT id FROM job_execution WHERE github_job_id=6")[0][0]
        self.assertEqual(evidence.get_test_outcomes(self.db, job_id)["totals"]["failed"], 1)

        output = io.StringIO()
        with patch.dict(os.environ, {"TRACEROOT_GITHUB_TOKEN": "t"}), patch("sys.stdout", output), \
                patch.object(GitHubClient, "compare_commits", return_value={"status": "BEHIND", "behind_by": 1}):
            self.assertEqual(cli.main(["--db", str(self.db), "run-comparison", "1", "11", "1"]), 0)
        self.assertEqual(json.loads(output.getvalue())["decision"]["selected_job_id"], 5)

    def test_junit_is_parsed_before_redaction(self):
        parsed = evidence.parse_junit_xml(
            b'<testsuite><properties><property name="DB_PASSWORD" value="hunter2"/></properties>'
            b'<testcase name="t" token="hunter2"><failure message="password=hunter2">login, password: hunter2'
            b'</failure></testcase></testsuite>')
        self.assertEqual(parsed["outcomes"][0]["observed_status"], "FAILED")
        self.assertNotIn("hunter2", parsed["canonical_redacted_text"])

    def test_unknown_key_ids_do_not_trigger_repeated_fetches(self):
        resolver, fetches = evidence.GitHubOIDCJWKSResolver(), []

        def refresh():
            fetches.append(1)
            resolver._keys, resolver._fetched_at = {"good": "key"}, time.time()

        resolver._refresh = refresh
        for i in range(20):
            with self.assertRaises(InputError):
                resolver(f"bogus-{i}")
        self.assertEqual(len(fetches), 1)
        self.assertEqual(resolver("good"), "key")
        resolver._attempted_at -= evidence.JWKS_MIN_REFRESH_SECONDS
        with self.assertRaises(InputError):
            resolver("rotated")
        self.assertEqual(len(fetches), 2)


class ApiTests(AuditCase):
    def setUp(self) -> None:
        super().setUp()
        self.first = ingest_fixture(self.db, attempt(job()))
        grant_user_role(self.db, 7, self.repo, "MAINTAINER")
        create_user_token(self.db, 7, "tok")
        self.server = create_webhook_server(self.db, "s", port=0, operator_token="op")
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, method: str, path: str, body: dict | None = None, **headers) -> tuple[int, dict]:
        with closing(http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=10)) as client:
            client.request(method, path, json.dumps(body) if body is not None else None,
                           {"Authorization": "Bearer tok", **headers})
            response = client.getresponse()
            return response.status, json.loads(response.read())

    def test_reanalysis_publishes_a_new_revision(self):
        uuid = self.query("SELECT attempt_uuid FROM run_attempt")[0][0]
        for key in ("one", "two"):
            status, _ = self.call("POST", f"/api/v1/attempts/{uuid}/analyses", {}, **{"Idempotency-Key": key})
            self.assertEqual(status, 202)
        analysis = self.call("GET", f"/api/v1/attempts/{uuid}")[1]["analysis"]
        self.assertEqual((analysis["revision"], analysis["stage"], analysis["outcome"]),
                         (3, "PUBLISHED", "INCONCLUSIVE"))
        self.assertEqual(self.call("GET", f"/api/v1/attempts/{uuid}/report")[1]["revision"], 3)

    def test_odd_input_gets_an_error_response(self):
        self.assertEqual(self.call("GET", f"/api/v1/runs/{10 ** 20}/attempts")[0], 404)
        self.assertEqual(self.call("POST", "/api/v1/webhooks/github", {},
                                   **{"X-Hub-Signature-256": "sha256=\xe9"})[0], 401)
        self.assertEqual(self.call("GET", "/api/v1/repositories/1/runs/1/attempts/1/report",
                                   Authorization="Bearer \xe9")[0], 401)
        feedback = f"/api/v1/diagnoses/{self.first['diagnosis_id']}/feedback"
        self.assertEqual(self.call("POST", feedback, {"feedback_type": "CORRECT", "claim_id": {"a": 1}})[0], 400)
        self.assertEqual(self.call("POST", feedback, {"feedback_type": ["CORRECT"]})[0], 400)
        self.assertEqual(self.call("GET", f"/api/v1/repositories/{self.repo}/runs?cursor=zz")[0], 400)

    def test_run_list_pages_through_everything_once(self):
        for run in (11, 12, 13):
            ingest_fixture(self.db, attempt(job(run), run=run))
        seen, cursor = [], ""
        while cursor is not None:
            _, page = self.call("GET", f"/api/v1/repositories/{self.repo}/runs?limit=2" + (cursor and f"&cursor={cursor}"))
            seen += [item["github_run_id"] for item in page["items"]]
            cursor = page["next_cursor"]
        self.assertEqual(seen, [13, 12, 11, 10])

    def test_configured_oidc_audience_reaches_the_server(self):
        with patch.dict(os.environ, {"TRACEROOT_OIDC_AUDIENCE": "mine"}), \
                patch("traceroot.server.create_webhook_server") as create:
            serve_webhooks(self.db, "s")
        self.assertEqual(create.call_args.kwargs["oidc_audience"], "mine")


class CliTests(AuditCase):
    def test_eval_collect_writes_evidence(self):
        folder = Path(self.temp.name)
        (folder / "m.json").write_text("{}")
        with patch("traceroot.cli.collect", return_value={"cases": []}):
            self.assertEqual(cli.main(["eval-collect", str(folder / "m.json"), str(folder / "out.json")]), 0)
        self.assertTrue((folder / "out.json").exists())


@unittest.skipUnless(shutil.which("bash") and shutil.which("gzip"), "needs bash and gzip")
class RestoreTests(AuditCase):
    def restore(self, archive: str) -> int:
        env = {**os.environ, "TRACEROOT_DB_PATH": self.db.name, "PYTHON": Path(sys.executable).as_posix()}
        return subprocess.run([shutil.which("bash"), (ROOT / "scripts" / "restore.sh").as_posix(), archive, "--confirm"],
                              cwd=self.temp.name, env=env, capture_output=True, timeout=60).returncode

    def test_bad_archive_leaves_live_database_and_good_one_replaces_it(self):
        folder, before = Path(self.temp.name), self.db.read_bytes()
        (folder / "bad.sql.gz").write_bytes(b"not gzip")
        with closing(sqlite3.connect(folder / "other.sqlite3")) as conn, conn:
            conn.execute("CREATE TABLE unrelated (a)")
        for archive in ("bad.sql.gz", "other.sqlite3"):
            self.assertNotEqual(self.restore(archive), 0)
            self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(list(folder.glob("*.restore.*")), [])

        register_repository(folder / "good.sqlite3", 77, "o", "restored")
        self.assertEqual(self.restore("good.sqlite3"), 0)
        self.assertEqual(self.query("SELECT github_repo_id FROM repository"), [(77,)])
        self.assertEqual(len(list(folder.glob("*.bak.*"))), 1)


if __name__ == "__main__":
    unittest.main()
