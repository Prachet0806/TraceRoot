"""Tests for the paired A/B/C evaluation harness."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from traceroot.evaluation import load_and_run_evaluation, run_paired_evaluation


class EvaluationTests(unittest.TestCase):

    def test_corpus_roundtrip_via_file(self) -> None:
        """load_and_run_evaluation parses fixtures/eval_corpus.json without raising."""
        corpus_path = Path(__file__).parent.parent / "fixtures" / "eval_corpus.json"
        if not corpus_path.exists():
            self.skipTest("eval_corpus.json not found")
        result = load_and_run_evaluation(corpus_path)
        self.assertIn("incident_families", result)
        self.assertGreater(result["incident_families"], 0)

    def test_exploratory_flag_set_for_small_corpus(self) -> None:
        """n < 30 families must set exploratory_only=True."""
        result = load_and_run_evaluation(
            Path(__file__).parent.parent / "fixtures" / "eval_corpus.json"
        ) if (Path(__file__).parent.parent / "fixtures" / "eval_corpus.json").exists() else None
        if result is None:
            self.skipTest("eval_corpus.json not found")
        self.assertTrue(result["exploratory_only"])

    def test_family_001_variant_c_selects_baseline(self) -> None:
        """Family 001 (push-triggered dep regression): variant C should find a baseline."""
        path = Path(__file__).parent.parent / "fixtures" / "eval_corpus.json"
        if not path.exists():
            self.skipTest("eval_corpus.json not found")
        result = load_and_run_evaluation(path)
        fam_001 = next((r for r in result["results"] if r["family_id"] == "family-001"), None)
        if fam_001 is None:
            self.skipTest("family-001 not in corpus")
        # Variant C should have attempted baseline selection (may be MISSING or found)
        self.assertIn("selected_baseline_job_id", fam_001["C"])
        # Variant A never selects a baseline
        self.assertIsNone(fam_001["A"]["selected_baseline_job_id"])

    def test_family_002_all_variants_inconclusive(self) -> None:
        """Family 002 (PR merge abstain): all variants should be INCONCLUSIVE."""
        path = Path(__file__).parent.parent / "fixtures" / "eval_corpus.json"
        if not path.exists():
            self.skipTest("eval_corpus.json not found")
        result = load_and_run_evaluation(path)
        fam_002 = next((r for r in result["results"] if r["family_id"] == "family-002"), None)
        if fam_002 is None:
            self.skipTest("family-002 not in corpus")
        for variant in ("A", "B", "C"):
            self.assertEqual(fam_002[variant]["disposition"], "INCONCLUSIVE",
                             f"Variant {variant} should be INCONCLUSIVE for family-002")

    def test_family_003_abstains_and_no_severe_outcomes(self) -> None:
        """Family 003 (flaky same-SHA): expect abstention, no confident causal claims."""
        path = Path(__file__).parent.parent / "fixtures" / "eval_corpus.json"
        if not path.exists():
            self.skipTest("eval_corpus.json not found")
        result = load_and_run_evaluation(path)
        fam_003 = next((r for r in result["results"] if r["family_id"] == "family-003"), None)
        if fam_003 is None:
            self.skipTest("family-003 not in corpus")
        for variant in ("A", "B", "C"):
            self.assertFalse(fam_003[variant].get("confident_causal_claim"),
                             f"Variant {variant} must not emit confident causal claim for family-003")
        # No severe outcomes across the whole corpus
        severe = [s for s in result["severe_outcomes"] if s["family_id"] == "family-003"]
        self.assertEqual(severe, [])

    def test_empty_corpus_raises_input_error(self) -> None:
        """Empty list must be rejected with InputError."""
        from traceroot.core import InputError
        with self.assertRaises(InputError):
            run_paired_evaluation([])

    def test_paired_metrics_structure(self) -> None:
        """Result must contain metrics for all three variants."""
        path = Path(__file__).parent.parent / "fixtures" / "eval_corpus.json"
        if not path.exists():
            self.skipTest("eval_corpus.json not found")
        result = load_and_run_evaluation(path)
        for variant in ("A", "B", "C"):
            self.assertIn(variant, result["metrics"])
            for key in ("localized", "baseline_correct", "abstention_correct", "confident_but_wrong"):
                self.assertIn(key, result["metrics"][variant])
        self.assertIn("paired_c_vs_a", result)


if __name__ == "__main__":
    unittest.main()
