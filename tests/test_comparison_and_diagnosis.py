from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from traceroot.comparison import evaluate_domain_comparison, run_baseline_comparison
from traceroot.core import ConflictError, InputError, get_report, register_repository, set_repository_policy
from traceroot.core import ingest_fixture
from traceroot.diagnosis import publish_diagnosis_revision
from traceroot.knowledge import create_issue, invoke_bounded_model, review_issue_mapping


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

    def test_issue_review_and_model_gateway_opt_in_and_budget(self) -> None:
        repo = register_repository(self.db, 42, "acme", "widget")
        with self.assertRaises(InputError):
            invoke_bounded_model(self.db, 42, "analyze", lambda p: {"hyp": p})

        set_repository_policy(self.db, repo["repository_uuid"], model_opt_in=True)
        with self.assertRaises(InputError):
            invoke_bounded_model(self.db, 42, "analyze", lambda p: {"hyp": p},
                                 requested_tools=["shell_exec"])

        res = invoke_bounded_model(self.db, 42, "token=ghp_123456789012345678901234",
                                   lambda p: {"seen": p})
        self.assertEqual(res["status"], "COMPLETED")
        self.assertNotIn("ghp_123456789012345678901234", res["hypotheses"]["seen"])

        def boom(_: str) -> dict:
            raise RuntimeError("provider down")

        failed = invoke_bounded_model(self.db, 42, "analyze", boom)
        self.assertEqual(failed["status"], "OUTCOME_UNKNOWN")

        issue = create_issue(self.db, 42, "Dependency regression")
        self.assertTrue(issue["issue_id"])


if __name__ == "__main__":
    unittest.main()
