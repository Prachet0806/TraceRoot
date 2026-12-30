"""General tool-error rules: each must explain a clear log and stay silent on a misleading one."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from traceroot.core import ingest_fixture
from traceroot.direct_diagnosis import find_direct_mechanism
from traceroot.tool_errors import find_tool_errors

EXIT = "##[error]Process completed with exit code 1.\n"


def step(output: str, command: str = "make check", end: str = EXIT) -> str:
    return f"##[group]Run {command}\n{command}\nshell: /usr/bin/bash -e {{0}}\n##[endgroup]\n{output}{end}"


MYPY = 'a.py:3: error: "X" has no attribute "y"  [attr-defined]\nFound 1 error in 1 file (checked 9 source files)\n'
TSC = "src/a.ts(3,5): error TS2322: Type 'string' is not assignable to type 'number'.\n"
ESLINT = "/w/src/a.js\n  3:5  error  'x' is not defined  no-undef\n\n✖ 1 problem (1 error, 0 warnings)\n"
PYTEST = ("E       NameError: name 'x' is not defined\n=== short test summary info ===\n"
          "FAILED tests/test_a.py::test_b - NameError: name 'x' is not defined\n=== 1 failed, 5 passed in 0.31s ===\n")
JEST = ("FAIL src/a.test.js\n  ● math › adds\n\n    expect(received).toBe(expected)\n\n    Expected: 3\n"
        "    Received: 4\n\n      at toBe (src/a.test.js:4:9)\n\nTests:       1 failed, 2 passed, 3 total\n"
        "Time:        1 s\nRan all test suites.\n")
VITEST = (" FAIL  src/a.test.ts > adds\nTypeError: f is not a function\n ❯ src/a.test.ts:4:9\n"
          "      Tests  1 failed | 2 passed (3)\n")
HOOK = ("trim trailing whitespace.....Passed\nruff format.....Failed\n- hook id: ruff-format\n"
        "- files were modified by this hook\n\n1 file reformatted\nAll changes made by hooks:\n"
        "diff --git a/src/a.py b/src/a.py\n")
NODE = "Error: No report files found in /w/reports\n    at merge (/w/cli.js:3:1)\n"
GIT = "##[error]fatal: could not read Username for 'https://github.com': terminal prompts disabled\n"
GIT_END = "##[error]The process '/usr/bin/git' failed with exit code 128\n"
HTTP = "##[error]Installation of Tool failed.\nReason: HTTP 503 - unavailable\n"
SPHINX = ("doc/a.rst:3: WARNING: unknown document: 'b'\n"
          "build finished with problems, 1 warning (with warnings treated as errors).\n")
BUILD = "error: Failed to build `pkg @ git+https://example.test/pkg`\ncc1: fatal error: pkg/a.c: No such file or directory\n"

PYLINT = "************* Module a.b\n##[warning]a/b.py:4:1: W0611: Unused import os (unused-import)\n"
ZIZMOR = (" INFO zizmor: v1.34.0\n INFO audit: zizmor: completed ./a.yml\n"
          "##[error].github/workflows/a.yml:8: unpinned action reference: is not pinned to a hash\n")
COVERAGE = "TOTAL  10  1  90%\nCoverage failure: total of 90 is less than fail-under=100\n"
PYTEST_COV = ("FAIL Required test coverage of 95% not reached. Total coverage: 90.00%\n"
              "=== 5 passed in 0.31s ===\n")
NETWORK = 'Get "https://api.example.test/pulls": dial tcp 192.0.2.1:443: i/o timeout\n'
TURBO = (TSC + "Found 1 error.\n\n[ELIFECYCLE] Command failed with exit code 2.\n\n Tasks:    2 successful, 3 total\n"
         "Cached:    0 cached, 3 total\n  Time:    3.6s\nFailed:    web#build\n\n ERROR  run failed: command  exited (2)\n")
CUSTOM_HOOK = "tidy.....Failed\n- hook id: tidy\n- exit code: 1\n\nsplit-assert: compare the fields in one assert\n --> a.py:3\n"
CHAINED = ("E   KeyError: 'a'\nE   ValueError: bad key\n=== short test summary info ===\n"
           "FAILED t.py::t[f(x, y)-1] - Val...\n=== 1 failed in 0.31s ===\n")
NX = ('##[group]❌ > nx run web:"test"\nError: Simulated failure\n    at render (a.js:1:1)\nlogged\n' + VITEST
      + "\n##[endgroup]\n✔  nx run docs:build\n│ 1 │ Failed Tasks │\n")
ANNOTATED = "##[warning]Source changed in packages/a, but no change file was provided.\n"
LABEL = 'echo "Cannot merge because of the label: "\necho "* $LABEL"\nexit 1'

CASES = (
    ("pylint", step(PYLINT), "checker-reported-errors", "pylint reported one message: a/b.py:4:1: W0611"),
    ("zizmor", step(ZIZMOR), "checker-reported-errors", "zizmor reported one finding: .github/workflows/a.yml:8"),
    ("coverage", step(COVERAGE), "coverage-below-minimum", "total of 90 is less than fail-under=100"),
    ("pytest-cov", step(PYTEST_COV), "coverage-below-minimum", "95% not reached"),
    ("network", step(NETWORK), "external-access-failed", "i/o timeout"),
    ("turbo", step(TURBO), "checker-reported-errors", "TS2322"),
    ("chained", step(CHAINED), "test-runner-reported-error", "t[f(x, y)-1]: ValueError: bad key"),
    ("annotated", step(ANNOTATED), "check-reported-problem", "no change file was provided"),
    ("label", step("Cannot merge because of the label: \n* DO NOT MERGE\n", LABEL), "check-reported-problem",
     "* DO NOT MERGE"),
    ("custom hook", step(CUSTOM_HOOK), "hook-reported-errors", "starts with: split-assert"),
    ("nx", step(NX), "test-runner-reported-error", "Nx task web:test failed. One test failed"),
    ("mypy", step(MYPY), "checker-reported-errors", 'mypy reported one error: a.py:3: error: "X" has no attribute'),
    ("tsc", step(TSC), "checker-reported-errors", "TS2322"),
    ("eslint", step(ESLINT), "checker-reported-errors", "'x' is not defined"),
    ("pytest", step(PYTEST), "test-runner-reported-error", "test_b: NameError: name 'x' is not defined"),
    ("jest", step(JEST), "test-runner-reported-error", "Expected: 3 Received: 4"),
    ("vitest", step(VITEST), "test-runner-reported-error", "f is not a function"),
    ("hook", step(HOOK), "hook-modified-files", "changed files: src/a.py"),
    ("node", step(NODE), "uncaught-exception", "No report files found"),
    ("script", step("", "actions/github-script@v9", "##[error]Unhandled error: Error: Title must be set\n"),
     "uncaught-exception", "Title must be set"),
    ("git", step(GIT * 3, "actions/checkout@v7", GIT_END), "external-access-failed", "could not read Username"),
    ("http", step(HTTP), "external-access-failed", "HTTP 503"),
    ("sphinx", step(SPHINX), "build-reported-errors", "unknown document"),
    ("build", step(BUILD), "build-reported-errors", "pkg/a.c"),
)


class ToolErrorTests(unittest.TestCase):
    def test_clear_logs_are_explained_and_cited(self):
        for name, log, rule, text in CASES:
            with self.subTest(name):
                (found,) = find_tool_errors(log)
                self.assertEqual(found.rule, rule)
                self.assertIn(text, found.text)
                self.assertTrue(all(1 <= a <= b <= len(log.splitlines()) for a, b in found.spans))

    def test_an_error_the_step_survived_is_not_blamed(self):
        for name, log, _, _ in CASES:
            # The error line is itself the end; bash -e stops after a hook; Nx is the step's only command.
            if name in ("script", "hook", "custom hook", "nx", "label"):
                continue
            with self.subTest(name, reason="another command ran afterwards"):
                self.assertEqual(find_tool_errors(log.replace("##[error]Process completed",
                                                              "Deploying to staging\nbye\n##[error]Process completed")
                                                  .replace(GIT_END, "Deploying to staging\n" + GIT_END)), [])
            with self.subTest(name, reason="the step tolerates failures"):
                self.assertEqual(find_tool_errors(log.replace("make check\nshell", "make check || true\nshell")
                                                  .replace("checkout@v7\nshell", "checkout@v7 || true\nshell")), [])
            with self.subTest(name, reason="a later step failed"):
                later = log.replace(EXIT, "").replace(GIT_END, "") + step("bye\n", "./deploy.sh")
                self.assertEqual(find_tool_errors(later), [])

    def test_incomplete_or_ambiguous_reports_abstain(self):
        many = "".join(f"FAILED t.py::t{i} - ValueError: {i}\n" for i in range(4))
        for name, output in (
            ("missing total", MYPY.splitlines()[0] + "\n"),
            ("more tests failed than are listed", PYTEST.replace("1 failed", "2 failed")),
            ("too many different errors", "=== short test summary info ===\n" + many + "=== 4 failed in 1.0s ===\n"),
            ("test without a reason", PYTEST.replace(" - NameError: name 'x' is not defined", "")
             .replace("E       NameError: name 'x' is not defined\n", "")),
            ("child process failure", PYTEST.replace("NameError: name 'x' is not defined",
                                                     "subprocess.CalledProcessError: Command 'x' failed")),
            ("wrapped command failure", NODE.replace("No report files found", "Command failed with exit code 1")),
            ("two failed hooks", HOOK + "mypy.....Failed\n- hook id: mypy\n- exit code: 1\n" + MYPY),
            ("failed hook without a reason", "custom.....Failed\n- hook id: custom\n- exit code: 1\n"),
            ("nx task without a failure count", NX.replace(VITEST, "")),
            ("a message about another job", "##[error]Some required jobs failed\n"),
            ("local server refused", "connect 127.0.0.1:80: i/o timeout\n"),
            ("low coverage next to failed tests", PYTEST_COV.replace("5 passed", "2 failed, 3 passed")),
            ("pylint format from another tool", PYLINT.partition("\n")[2].replace("##[warning]", "")),
            ("hook that only warned", CUSTOM_HOOK.replace("split-assert:", "npm warn")),
            ("warnings only", ESLINT.replace("(1 error, 0 warnings)", "(0 errors, 1 warning)")
             .replace("  error  ", "  warning  ")),
        ):
            with self.subTest(name):
                self.assertEqual(find_tool_errors(step(output)), [])

    def test_a_script_message_counts_only_right_before_its_exit(self):
        script = 'echo "Checking the title"\ngrep -q fix title.txt\necho "No fix in the title"\nexit 1'
        self.assertEqual(find_tool_errors(step("Checking the title\n", script)), [])
        self.assertEqual(len(find_tool_errors(step("Checking the title\nNo fix in the title\n", script))), 1)
        self.assertEqual(find_tool_errors(step("Checking the title\nother output\nNo fix in the title\n", script)), [])
        self.assertEqual(find_tool_errors(step(ANNOTATED, "node check.js\nnode other.js")), [])

    def test_only_the_last_retry_counts(self):
        retry = "##[group]Attempt 1\n" + JEST + "##[group]Attempt 2\n" + JEST.replace("Received: 4", "Received: 5")
        (found,) = find_tool_errors(step(retry, end="##[error]Final attempt failed. Child_process exited with error code 1\n"))
        self.assertIn("Received: 5", found.text)

    def test_dependabot_table_with_many_conflicts(self):
        row = "|   |   {} |\n"
        log = ("| security_update_not_possible | { |\n" + row.format('"dependency-name": "a",')
               + row.format('"latest-resolvable-version": "1.0",') + row.format('"lowest-non-vulnerable-version": "2.0",')
               + row.format('"name": "b",') * 200 + "##[error]Dependabot encountered an error performing the update\n")
        self.assertIn("patched version of a", find_direct_mechanism(log).text)

    def test_run_level_claims(self):
        def report(name, jobs):
            with tempfile.TemporaryDirectory() as folder:
                return ingest_fixture(Path(folder) / name, {
                    "repository_id": 1, "github_run_id": 2, "attempt_number": 1, "conclusion": "failure",
                    "jobs": [{"github_job_id": i, "name": label, "conclusion": "failure", "log": log}
                             for i, (label, log) in enumerate(jobs, 1)]})

        relay = step("# ❌ Some of the required to succeed jobs failed 😢\n❌ test → 🔴 failure [required to succeed]\n")
        matrix = report("matrix", [(f"test ({i})", step(PYTEST)) for i in range(20)] + [("check", relay)])
        self.assertEqual((matrix["disposition"], len(matrix["claims"])), ("SUPPORTED_WITH_LIMITATIONS", 1))
        mixed = report("mixed", [("test (1)", step(PYTEST)), ("test (2)", step(PYTEST)), ("lint", step(MYPY)),
                                 ("other", step("bye\n"))])
        self.assertEqual((mixed["disposition"], len(mixed["claims"])), ("INCONCLUSIVE", 2))


if __name__ == "__main__":
    unittest.main()
