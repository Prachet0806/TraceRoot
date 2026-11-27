from __future__ import annotations

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from traceroot.core import (ConflictError, InputError, get_cited_lines, get_report,
                            ingest_fixture, markdown_report)


def fixture(attempt: int = 1, log: str | None = None) -> dict:
    return {
        "repository_id": 42,
        "github_run_id": 9001,
        "attempt_number": attempt,
        "conclusion": "failure",
        "jobs": [{
            "github_job_id": 1000 + attempt,
            "name": "test-python",
            "conclusion": "failure",
            "log": log if log is not None else (
                "Traceback (most recent call last):\n"
                "  File \"tests/test_api.py\", line 7, in test_api\n"
                "AssertionError: token=github_pat_abcdefghijklmnopqrstuvwxyz123456\n"
                "FAILED tests/test_api.py::test_api - AssertionError\n"
            ),
        }],
    }


class CoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "test.sqlite3"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_redacts_before_parsing_and_citations_resolve(self) -> None:
        report = ingest_fixture(self.db, fixture())
        self.assertEqual(report["disposition"], "INCONCLUSIVE")
        self.assertTrue(report["analysis_snapshot_id"])
        self.assertEqual(len(report["groups"]), 2)
        observation = report["groups"][0]["observations"][0]
        citation = observation["citation"]
        text = get_cited_lines(self.db, citation["evidence_version_id"],
                               citation["content_hash"], citation["line_start"],
                               citation["line_end"])
        self.assertIn("[REDACTED]", text)
        self.assertNotIn("github_pat_abcdefghijklmnopqrstuvwxyz123456", text)
        with self.assertRaises(InputError):
            get_cited_lines(self.db, citation["evidence_version_id"], "wrong-hash",
                            citation["line_start"], citation["line_end"])
        with closing(sqlite3.connect(self.db)) as conn:
            stored = " ".join(str(row) for table in ("evidence_version", "observation", "diagnosis")
                              for row in conn.execute(f"SELECT * FROM {table}"))
        self.assertNotIn("github_pat_abcdefghijklmnopqrstuvwxyz123456", stored)

    def test_replay_is_idempotent_and_conflicting_log_is_rejected(self) -> None:
        first = ingest_fixture(self.db, fixture())
        second = ingest_fixture(self.db, fixture())
        self.assertEqual(first, second)
        with self.assertRaises(ConflictError):
            ingest_fixture(self.db, fixture(log="FAILED tests/test_api.py::test_api - new failure"))
        self.assertEqual(get_report(self.db, 42, 9001, 1), first)

    def test_attempts_are_separate(self) -> None:
        first = ingest_fixture(self.db, fixture(1))
        second = ingest_fixture(self.db, fixture(2))
        self.assertNotEqual(first["analysis_snapshot_id"], second["analysis_snapshot_id"])
        self.assertNotEqual(first["groups"][0]["observations"][0]["citation"]["evidence_version_id"],
                            second["groups"][0]["observations"][0]["citation"]["evidence_version_id"])

    def test_unparsed_log_abstains_and_markdown_is_inert(self) -> None:
        item = fixture(log="unknown failure <script>alert(1)</script>")
        item["jobs"][0]["name"] = "job <script>alert(1)</script>"
        report = ingest_fixture(self.db, item)
        self.assertEqual(report["groups"], [])
        rendered = markdown_report(report)
        self.assertNotIn("<script>", rendered)
        self.assertIn("INCONCLUSIVE", rendered)


if __name__ == "__main__":
    unittest.main()
