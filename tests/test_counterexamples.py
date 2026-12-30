from __future__ import annotations

import json
import unittest

from traceroot.counterexamples import DEFAULT_CORPUS, DEFAULT_REVIEW, run_counterexamples, strong_gate_status
from traceroot.diagnosis import verify_claims


class CounterexampleCorpusTests(unittest.TestCase):
    def setUp(self):
        self.corpus = json.loads(DEFAULT_CORPUS.read_text(encoding="utf-8"))

    def test_current_verifier_passes_every_counterexample_even_when_strong_is_requested(self):
        run = run_counterexamples(self.corpus)
        self.assertTrue(run["all_passed"], [r for r in run["results"] if not r["passed"]])
        self.assertGreaterEqual(run["cases"], 15)
        covered = {case["case_id"] for case in self.corpus["cases"]}
        for required in ("coincident-single-change", "multiple-co-changes", "shared-lineage-log-junit",
                         "same-sha-pass", "missing-runtime", "pr-merge-ancestry", "truncated-diff",
                         "generated-code", "external-intervention"):
            self.assertIn(required, covered)

    def test_overconfident_verifier_is_caught(self):
        def overconfident(report, **kwargs):
            result = verify_claims(report, **kwargs)
            result["disposition"] = "STRONGLY_SUPPORTED"
            return result

        run = run_counterexamples(self.corpus, overconfident)
        self.assertFalse(run["all_passed"])
        self.assertIn("coincident-single-change", {r["case_id"] for r in run["results"] if not r["passed"]})

    def test_comparative_claim_without_citations_is_caught(self):
        def leaky(report, **kwargs):
            result = verify_claims(report, **kwargs)
            result["claims"].append({"claim_type": "COMPARATIVE", "strength": "FACTUAL"})
            return result

        failing = {r["case_id"] for r in run_counterexamples(self.corpus, leaky)["results"] if not r["passed"]}
        self.assertIn("no-baseline", failing)

    def test_strong_gate_stays_closed_without_approved_review(self):
        run = run_counterexamples(self.corpus)
        review = json.loads(DEFAULT_REVIEW.read_text(encoding="utf-8"))
        self.assertEqual(strong_gate_status(run, review)["status"], "CLOSED")
        approved = {"decision": "APPROVED", "reviewers": ["a", "b"], "rule_version": run["rule_version"],
                    "corpus_sha256": run["corpus_sha256"]}
        self.assertEqual(strong_gate_status(run, approved)["status"], "CLOSED")


if __name__ == "__main__":
    unittest.main()
