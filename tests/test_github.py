from __future__ import annotations

import unittest

from traceroot.github import GitHubClient, GitHubError, Response


class FakeTransport:
    def __init__(self, bad_redirect: bool = False) -> None:
        self.calls = []
        self.bad_redirect = bad_redirect

    def request(self, url, headers, limit):
        self.calls.append((url, headers))
        if url.endswith("/repos/acme/widget"):
            return Response(200, b'{"id":42}', {})
        if url.endswith("/actions/runs/9001/attempts/1"):
            return Response(200, b'{"id":9001,"run_attempt":1,"conclusion":"failure","repository":{"id":42}}', {})
        if "/attempts/1/jobs?" in url:
            return Response(200, b'{"jobs":[{"id":1001,"run_id":9001,"name":"test","status":"completed","conclusion":"failure"}]}', {})
        if url.endswith("/actions/jobs/1001/logs"):
            host = "evil.example" if self.bad_redirect else "logs.githubusercontent.com"
            return Response(302, b"", {"Location": f"https://{host}/signed"})
        if url.endswith("/signed"):
            return Response(200, b"FAILED tests/test_api.py::test_api - AssertionError\n", {})
        raise AssertionError(url)


class GitHubTests(unittest.TestCase):
    def test_attempt_specific_collection_and_redirect_drops_token(self):
        transport = FakeTransport()
        result = GitHubClient("installation-secret", transport).collect_attempt("acme", "widget", 9001, 1)
        self.assertEqual(result["attempt_number"], 1)
        self.assertEqual(result["conclusion"], "failure")  # attempt 1, whatever later attempts did
        self.assertEqual(result["jobs"][0]["github_job_id"], 1001)
        self.assertIn("FAILED", result["jobs"][0]["log"])
        self.assertTrue(any("/attempts/1/jobs" in url for url, _ in transport.calls))
        download_headers = transport.calls[-1][1]
        self.assertNotIn("Authorization", download_headers)

    def test_untrusted_redirect_rejected(self):
        with self.assertRaises(GitHubError):
            GitHubClient("installation-secret", FakeTransport(True)).collect_attempt("acme", "widget", 9001, 1)


if __name__ == "__main__":
    unittest.main()
