from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from traceroot.comparison import evaluate_domain_comparison, run_baseline_comparison
from traceroot.core import get_report, register_repository
from traceroot.core import ingest_fixture
from traceroot.diagnosis import publish_diagnosis_revision
from traceroot.core import delete_evidence, get_cited_lines
from traceroot.knowledge import create_issue


class ComparisonAndDiagnosisTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "cmp.sqlite3"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_declared_vs_installed_dependencies_never_conflated(self) -> None:
        domains = evaluate_domain_comparison(
            {"declared_dependencies": "lock-v1", "installed_dependencies": None, "source": "sha2"},
            {"declared_dependencies": "lock-v1", "installed_dependencies": "pkg==1.0", "source": "sha1"},
        )
        self.assertEqual(domains["declared_dependencies"]["status"], "MATCH")
        self.assertEqual(domains["installed_dependencies"]["status"], "UNKNOWN")

    def test_baseline_comparison_and_claim_verification_revision(self) -> None:
        # Ingest passing baseline run 100
        ingest_fixture(self.db, {
            "repository_id": 42,
            "github_run_id": 100,
            "attempt_number": 1,
            "conclusion": "success",
            "workflow_id": 7,
            "event_type": "push",
            "branch": "main",
            "head_sha": "sha-good",
            "completed_at_epoch": 1000,
            "jobs": [{
                "github_job_id": 500,
                "name": "test",
                "conclusion": "success",
                "log": "",
                "checkout_status": "INSTRUMENTED_CHECKOUT",
                "checked_out_sha": "sha-good",
                "environment": {"runtime": "py3.12", "dependencies": "pkg==1.0", "source": "sha-good"},
            }],
        })
        # Ingest failing run 101
        rev1 = ingest_fixture(self.db, {
            "repository_id": 42,
            "github_run_id": 101,
            "attempt_number": 1,
            "conclusion": "failure",
            "workflow_id": 7,
            "event_type": "push",
            "branch": "main",
            "head_sha": "sha-bad",
            "completed_at_epoch": 2000,
            "jobs": [{
                "github_job_id": 501,
                "name": "test",
                "conclusion": "failure",
                "log": "FAILED tests/test_api.py::test_api - AssertionError\n",
                "checkout_status": "INSTRUMENTED_CHECKOUT",
                "checked_out_sha": "sha-bad",
                "environment": {"runtime": "py3.12", "dependencies": "pkg==2.0", "source": "sha-bad"},
            }],
        })
        self.assertEqual(rev1["disposition"], "INCONCLUSIVE")

        cmp_res = run_baseline_comparison(
            self.db, 42, 101, 1, mechanism="IMPORT_OR_INSTALL",
            compare_fn=lambda base, head: {"status": "BEHIND", "behind_by": 1},
        )
        self.assertEqual(cmp_res["decision"]["status"], "FULL_COMPARABILITY")
        self.assertEqual(cmp_res["decision"]["selected_job_id"], 500)

        # Without confirmed mechanistic link, disposition remains INCONCLUSIVE
        rev2 = publish_diagnosis_revision(
            self.db, 42, 101, 1,
            baseline_decision_id=cmp_res["baseline_decision_id"],
            mechanistic_link_confirmed=False,
        )
        self.assertEqual(rev2["revision"], 2)
        self.assertEqual(rev2["disposition"], "INCONCLUSIVE")
        self.assertEqual(get_report(self.db, 42, 101, 1)["revision"], 2)
        claim = next(claim for claim in rev2["claims"] if claim["claim_type"] == "COMPARATIVE")
        self.assertEqual({link["side"] for link in claim["evidence_links"]}, {"failing", "passing"})
        for link in claim["evidence_links"]:
            content = get_cited_lines(self.db, link["evidence_version_id"], link["content_hash"], **link["span"])
            self.assertIn(f'"github_job_id": {link["job_id"]}', content)
            self.assertIn('"checkout_status": "INSTRUMENTED_CHECKOUT"', content)
        passing = next(link for link in claim["evidence_links"] if link["side"] == "passing")
        self.assertEqual(delete_evidence(self.db, passing["evidence_version_id"]), 1)
        self.assertEqual(next(row for row in get_report(self.db, 42, 101, 1)["claims"]
                              if row["claim_type"] == "COMPARATIVE")["strength"], "UNSUPPORTED")
        reviewed = publish_diagnosis_revision(self.db, 42, 101, 1,
                                             baseline_decision_id=cmp_res["baseline_decision_id"])
        self.assertFalse(any(row["claim_type"] == "COMPARATIVE" for row in reviewed["claims"]))

    def test_create_issue(self) -> None:
        register_repository(self.db, 42, "acme", "widget")
        issue = create_issue(self.db, 42, "Dependency regression")
        self.assertTrue(issue["issue_id"])


if __name__ == "__main__":
    unittest.main()
