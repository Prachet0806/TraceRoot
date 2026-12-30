from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from traceroot.core import get_cited_lines, ingest_fixture


def attempt(run_id: int, log: str) -> dict:
    return {"repository_id": 1152632713, "github_run_id": run_id,
            "attempt_number": 1, "conclusion": "failure",
            "jobs": [{"github_job_id": run_id + 1, "name": "frontend",
                      "conclusion": "failure", "log": log}]}


class JavaScriptTypeScriptObservationsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "js-ts.sqlite3"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def observations(self, run_id: int, log: str) -> list[dict]:
        report = ingest_fixture(self.db, attempt(run_id, log))
        self.assertEqual(report["disposition"], "INCONCLUSIVE")
        return [item for group in report["groups"] for item in group["observations"]]

    def assert_citation(self, observation: dict, expected: str) -> None:
        citation = observation["citation"]
        cited = get_cited_lines(self.db, citation["evidence_version_id"],
                                citation["content_hash"], citation["line_start"],
                                citation["line_end"])
        self.assertIn(expected, cited)

    def test_legacylock_npm_peer_conflict(self) -> None:
        observations = self.observations(45060504766, "\n".join([
            "2026-11-22T19:23:53.6610701Z \x1b[36;1mnpm ci\x1b[0m",
            "2026-11-22T19:23:54.1240301Z npm error code ERESOLVE",
            "2026-11-22T19:23:54.1241119Z npm error ERESOLVE could not resolve",
            "2026-11-22T19:23:54.1256945Z npm error Could not resolve dependency:",
            "2026-11-22T19:23:54.1257401Z npm error peer eslint@\"^7.23.0 || ^8.0.0 || ^9.0.0\" from eslint-config-next@15.5.29",
        ]))
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0]["kind"], "NPM_INSTALL_ERROR")
        self.assertEqual(observations[0]["error_class"], "ERESOLVE")
        self.assert_citation(observations[0], "ERESOLVE could not resolve")

    def test_legacylock_eslint_parser_failure(self) -> None:
        observations = self.observations(44741541563, "\n".join([
            "2026-11-20T13:07:44.7280011Z typescript-eslint does not support TS 7.0.",
            "2026-11-20T13:07:44.7389954Z ESLint: 8.57.0",
            "2026-11-20T13:07:44.7392313Z Error: Failed to load parser '@typescript-eslint/parser': typescript-eslint does not support TS 7.0.",
            "2026-11-20T13:07:44.7526327Z ##[error]Process completed with exit code 2.",
        ]))
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0]["kind"], "ESLINT_PARSER_ERROR")
        self.assert_citation(observations[0], "Failed to load parser")

    def test_typescript_diagnostics_and_next_build_failure(self) -> None:
        observations = self.observations(45060494723, "\n".join([
            "src/app.ts(12,3): error TS2322: Type 'string' is not assignable to type 'number'.",
            "src/util.ts:7:5 - error TS2345: Argument of type 'number' is not assignable.",
            "2026-11-22T19:24:03.7543581Z Error: Turbopack build failed with 1 error:",
            "2026-11-22T19:24:03.7544008Z ./app/globals.css",
            "2026-11-22T19:24:03.7544477Z Error: Error evaluating Node.js code",
            "2026-11-22T19:24:03.7546110Z Error: It looks like you're trying to use `tailwindcss` directly as a PostCSS plugin.",
        ]))
        self.assertEqual([item["kind"] for item in observations],
                         ["TYPESCRIPT_DIAGNOSTIC", "TYPESCRIPT_DIAGNOSTIC", "JS_BUILD_ERROR"])
        self.assertEqual([item["error_class"] for item in observations[:2]], ["TS2322", "TS2345"])
        self.assert_citation(observations[2], "PostCSS plugin")

    def test_eslint_rule_diagnostic_cites_file_and_error(self) -> None:
        observations = self.observations(12347, "\n".join([
            "src/app.tsx",
            "  12:3  error  Unexpected any. Specify a different type  @typescript-eslint/no-explicit-any",
            "\u2716 1 problem (1 error, 0 warnings)",
        ]))
        self.assertEqual(len(observations), 1)
        self.assertEqual(observations[0]["kind"], "ESLINT_DIAGNOSTIC")
        self.assertEqual(observations[0]["error_class"], "@typescript-eslint/no-explicit-any")
        self.assert_citation(observations[0], "src/app.tsx")

    def test_unrelated_warnings_and_exit_code_abstain(self) -> None:
        observations = self.observations(12345, "\n".join([
            "2026-11-20T13:07:44.7280011Z warning: typescript-eslint does not support TS 7.0.",
            "2026-11-20T13:07:44.7389954Z Error: Failed to load parser for generic-tool",
            "2026-11-20T13:07:44.7526327Z ##[error]Process completed with exit code 2.",
        ]))
        self.assertEqual(observations, [])

    def test_redaction_precedes_js_extraction(self) -> None:
        secret = "github_pat_abcdefghijklmnopqrstuvwxyz123456"
        observations = self.observations(12346, f"npm error code ERESOLVE\nnpm error ERESOLVE token={secret}")
        self.assertEqual(len(observations), 1)
        self.assertNotIn(secret, observations[0]["message"])
        self.assert_citation(observations[0], "[REDACTED]")

    def test_github_timestamped_python_traceback_still_resolves(self) -> None:
        observations = self.observations(12348, "\n".join([
            "2026-11-20T13:07:44.1000000Z Traceback (most recent call last):",
            "2026-11-20T13:07:44.2000000Z   File \"tests/test_api.py\", line 7, in test_api",
            "2026-11-20T13:07:44.3000000Z AssertionError: expected 200, got 500",
            "2026-11-20T13:07:44.4000000Z FAILED tests/test_api.py::test_api - AssertionError",
        ]))
        self.assertEqual([item["kind"] for item in observations],
                         ["PYTHON_TRACEBACK", "PYTEST_FAILURE"])
        self.assert_citation(observations[0], "Traceback (most recent call last)")


if __name__ == "__main__":
    unittest.main()
