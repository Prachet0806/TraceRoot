from __future__ import annotations

import unittest
import tempfile
from pathlib import Path

from traceroot.core import ingest_fixture
from traceroot.log_parser import parse_observations


class LogParserCoverageTests(unittest.TestCase):
    def test_supported_failure_families_have_resolvable_spans(self) -> None:
        cases = [
            ("python chained traceback", "Traceback (most recent call last):\n"
             "  File \"app.py\", line 4, in run\n"
             "ValueError: invalid input\n"
             "During handling of the above exception, another exception occurred:\n"
             "Traceback (most recent call last):\n"
             "  File \"app.py\", line 7, in run\n"
             "RuntimeError: failed to process", "PYTHON_TRACEBACK", 2),
            ("pytest assertion and setup", "FAILED tests/test_api.py::test_get - assert 500 == 200\n"
             "ERROR tests/test_api.py::test_post - RuntimeError: database unavailable",
             "PYTEST_ERROR", 2),
            ("pytest collection", "ERROR collecting tests/test_import.py\n"
             "ImportError while importing test module", "PYTEST_COLLECTION_ERROR", 1),
            ("unittest", "FAIL: test_total (tests.test_billing.BillingTests)\n"
             "AssertionError: 2 != 3", "UNITTEST_FAILURE", 1),
            ("python compile", "*** Error compiling 'pkg/broken.py'...\n"
             "  File \"pkg/broken.py\", line 3\n"
             "SyntaxError: invalid syntax", "PYTHON_COMPILE_ERROR", 1),
            ("python direct syntax", "  File \"app.py\", line 3\n"
             "    if True print('bad')\nSyntaxError: invalid syntax",
             "PYTHON_SYNTAX_ERROR", 1),
            ("custom Python exception", "Traceback (most recent call last):\n"
             "  File \"app.py\", line 1, in main\n"
             "DatabaseUnavailable: could not connect", "PYTHON_TRACEBACK", 1),
            ("pytest progress", "tests/test_api.py::test_get FAILED [100%]",
             "PYTEST_FAILURE", 1),
            ("pip resolution", "ERROR: No matching distribution found for package==99.0",
             "PIP_INSTALL_ERROR", 1),
            ("ruff lint", "src/app.py:4:1: F401 os imported but unused",
             "PYTHON_LINT_ERROR", 1),
            ("mypy type", "src/app.py:7: error: Incompatible return value type [return-value]",
             "PYTHON_TYPE_ERROR", 1),
            ("typescript bare diagnostic", "error TS2304: Cannot find name 'client'.",
             "TYPESCRIPT_DIAGNOSTIC", 1),
            ("next type build", "Type error: Property 'id' does not exist on type 'User'.",
             "TYPESCRIPT_BUILD_ERROR", 1),
            ("npm missing script", "npm error Missing script: \"build\"",
             "NPM_SCRIPT_ERROR", 1),
            ("jest suite", "FAIL src/cart.test.js\n  ● cart › adds item",
             "JS_TEST_FAILURE", 1),
            ("vitest case", "FAIL src/cart.spec.ts > cart > adds item",
             "JS_TEST_FAILURE", 1),
            ("playwright line reporter", "1) dot-reporter.spec.ts:20:1 › render expected ==================",
             "JS_TEST_FAILURE", 1),
            ("playwright project reporter", "1) [chromium] › tests/cart.spec.ts:20:1 › adds item",
             "JS_TEST_FAILURE", 1),
            ("node runtime", "TypeError: cannot read properties of undefined\n"
             "    at render (/home/runner/app/src/index.js:12:4)", "NODE_EXCEPTION", 1),
            ("node generic error", "Error: Cannot find module './missing'\n"
             "    at Module._resolveFilename (node:internal/modules/cjs/loader:1200:15)",
             "NODE_EXCEPTION", 1),
            ("webpack module", "Module not found: Can't resolve './missing'",
             "JS_BUNDLER_ERROR", 1),
            ("vite rollup", "[vite]: Rollup failed to resolve import \"./missing\" from \"src/main.ts\"",
             "JS_BUNDLER_ERROR", 1),
            ("esbuild", "✘ [ERROR] Could not resolve \"./missing\"",
             "JS_BUNDLER_ERROR", 1),
        ]
        for name, log, expected_kind, minimum in cases:
            with self.subTest(name=name):
                observations = parse_observations(log)
                self.assertGreaterEqual(len(observations), minimum)
                self.assertIn(expected_kind, [obs["kind"] for obs in observations])
                source_lines = log.splitlines()
                for obs in observations:
                    self.assertGreaterEqual(obs["line_start"], 1)
                    self.assertLessEqual(obs["line_end"], len(source_lines))
                    self.assertLessEqual(obs["line_start"], obs["line_end"])
                    self.assertTrue(obs["fingerprint"])

    def test_warnings_passes_and_unrelated_text_abstain(self) -> None:
        log = "\n".join([
            "PASS src/cart.test.ts",
            "src/app.ts:3:1 - warning TS2345: informational only",
            "src/app.py:5: note: Some type information",
            "npm WARN deprecated package",
            "##[error]Process completed with exit code 1.",
            "This documentation includes the phrase Module not found: but no diagnostic.",
            "TypeError: example in a README",
        ])
        self.assertEqual(parse_observations(log), [])

    def test_recovered_error_in_successful_job_is_not_reported_as_failure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            report = ingest_fixture(Path(directory) / "test.sqlite3", {
                "repository_id": 42, "github_run_id": 222, "attempt_number": 1,
                "conclusion": "failure", "jobs": [
                    {"github_job_id": 1, "name": "retried-install", "conclusion": "success",
                     "log": "npm error code ERESOLVE\nnpm error ERESOLVE could not resolve"},
                    {"github_job_id": 2, "name": "unparsed-failure", "conclusion": "failure",
                     "log": "unknown tool failed"},
                ],
            })
        self.assertEqual(report["groups"], [])
        self.assertEqual(len(report["jobs"]), 2)


if __name__ == "__main__":
    unittest.main()
