from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from traceroot.core import ingest_fixture
from traceroot.direct_diagnosis import find_direct_mechanism

EXIT = "##[error]Process completed with exit code 1.\n"
AUDIT = "##[group]Run npm audit --audit-level=critical\n2 vulnerabilities (1 high, 1 critical)\n" + EXIT
RUFF = "##[group]Run ruff format --check ./src\n2 files would be reformatted\n" + EXIT
MYPY = ("##[group]Run pre-commit\n- hook id: mypy\n- exit code: 1\n"
        '  src/calc.py:7: error: Argument has incompatible type "list[int]"; expected "set[int]"\n'
        "Found 1 error in 1 file (checked 5 source files)\n" + EXIT)
WHEEL = ("##[group]Run tox -e test\nclang: fatal error: 'net/codec.h': No such file or directory\n"
         "ERROR: Failed building wheel for encoder\n"
         "test: exit 1 /tmp/example> python -m pip install encoder pid=14\n" + EXIT)
PYTEST = ("##[group]Run pytest\n___________ ERROR at setup of TestReader.test_reads ___________\n"
          "items = []\n>     return checked(items)\nE     ValueError: items must be populated\n"
          "ERROR tests/test_reader.py::TestReader::test_reads - ValueError: items must be populated\n" + EXIT)
DEPENDABOT = ('| security_update_not_possible | {\n'
              '|                              | "dependency-name": "serializer",\n'
              '|                              | "latest-resolvable-version": "2.0",\n'
              '|                              | "lowest-non-vulnerable-version": "2.1",\n'
              "##[error]Dependabot encountered an error performing the update\n")


class TerminalEvidenceTests(unittest.TestCase):
    def test_requires_the_matching_terminal_condition(self):
        for log, rule, weaken in (
            (AUDIT, "npm-audit-threshold", lambda s: s.replace("1 critical", "1 moderate")),
            (RUFF, "ruff-format-check", lambda s: s.replace("--check ", "")),
            (MYPY, "mypy-hook-type-error", lambda s: s.replace("Found 1", "Found 2")),
            (WHEEL, "native-wheel-missing-header", lambda s: s.replace("No such file or directory", "Unknown error")),
            (PYTEST, "pytest-setup-exception", lambda s: s.replace("ERROR at setup", "FAILURE in")),
            (DEPENDABOT, "dependabot-unresolvable-fix", lambda s: s.replace("lowest-non-vulnerable-version", "unknown")),
        ):
            with self.subTest(rule=rule):
                mechanism = find_direct_mechanism(log)
                self.assertEqual(mechanism.rule, rule)
                self.assertTrue(all(1 <= a <= b <= len(log.splitlines()) for a, b in mechanism.spans))
                self.assertIsNone(find_direct_mechanism(weaken(log)))

    def test_primary_jobs_must_agree_and_status_relays_must_match(self):
        def replay(name, logs):
            jobs = [{"github_job_id": i, "name": label, "conclusion": "failure", "log": log}
                    for i, (label, log) in enumerate(logs, 1)]
            with tempfile.TemporaryDirectory() as d:
                return ingest_fixture(Path(d) / f"{name}.sqlite", {
                    "repository_id": 1, "github_run_id": 2, "attempt_number": 1,
                    "conclusion": "failure", "jobs": jobs,
                })

        status = ("# ❌ Some of the required to succeed jobs failed\n"
                  "📝 compile → ❌ failure [required to succeed]\n" + EXIT)
        corroborated = replay("matching", [("compile (macOS)", WHEEL), ("summary", status)])
        self.assertEqual(corroborated["claims"][0]["rule_id"], "native-wheel-missing-header")
        identical = replay("matrix", [("lint A", RUFF), ("lint B", RUFF)])
        self.assertEqual({link["job_id"] for link in identical["claims"][0]["evidence_links"]}, {1, 2})
        for name, logs in (
            ("wrong relay", [("compile (macOS)", WHEEL), ("summary", status.replace("compile →", "tests →"))]),
            ("conflicting", [("build", WHEEL), ("style", RUFF)]),
            ("unknown", [("build", WHEEL), ("fetch", "unexpected HTTP 504\n" + EXIT)]),
        ):
            with self.subTest(name=name):
                self.assertEqual(replay("ambiguous", logs)["disposition"], "INCONCLUSIVE")
