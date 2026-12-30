"""End-to-end tests for the E0 evaluation protocol controls (no network, no model)."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from traceroot.benchmark import Diagnosis, run_benchmark
from traceroot.core import InputError
from traceroot.eval_cli import compare_builds, main as eval_main
from traceroot.eval_corpus import CachedCollectionClient, freeze, label_template
from traceroot.eval_protocol import (HELD_OUT_MINIMUMS, apply_review, assign_splits, authorize_holdout,
                                     check_contamination, cohen_kappa, corpus_composition, evaluate_gates,
                                     export_review_sheet, freeze_build, freeze_protocol, merge_reviews,
                                     verify_build, verify_protocol)

RULE_FREEZE = "2026-12-10T00:00:00Z"


def make_snapshot(repos: int, per_repo: int, *, started: str = "2026-12-11T10:00:00Z") -> dict:
    cases = []
    for r in range(repos):
        for i in range(per_repo):
            run_id = 1000 * (r + 1) + i
            job_id = run_id * 10
            log = ("setup\n" * 3 + "Traceback (most recent call last):\n"
                   f'  File "pkg/mod{i}.py", line 3, in f\nImportError: missing module m{i}\n')
            cases.append({
                "case_id": f"{r + 1}:{run_id}:1",
                "source": {"repository": f"owner{r}/repo{r}", "run_id": run_id, "attempt": 1},
                "failing_attempt": {"repository_id": r + 1, "github_run_id": run_id, "attempt_number": 1,
                                    "conclusion": "failure", "run_started_at": started, "event_type": "push",
                                    "jobs": [{"github_job_id": job_id, "name": "test", "conclusion": "failure",
                                              "log": log}]},
                "candidate_attempts": [], "candidate_exclusions": [], "ancestry_map": {},
            })
    return {"schema_version": 1, "redaction_version": "patterns-2", "sampling_manifest_sha256": "x",
            "cases": cases, "exclusions": []}


def fill_labels(snapshot: dict, *, unresolved_every: int = 4, reviewer: str = "alice") -> dict:
    labels = label_template(snapshot)
    for index, label in enumerate(labels["labels"]):
        case = next(c for c in snapshot["cases"] if c["case_id"] == label["case_id"])
        job = case["failing_attempt"]["jobs"][0]
        unresolved = index % unresolved_every == 0
        label.update(category="unresolved" if unresolved else "configuration",
                     ground_truth="unresolved" if unresolved else "confirmed_fix",
                     failed_job_id=job["github_job_id"],
                     accepted_causes=[] if unresolved else [job["log"].splitlines()[-1]],
                     supporting_spans=[{"job_id": job["github_job_id"], "line_start": 4, "line_end": 6}],
                     baseline_eligible=False, reviewers=[reviewer], adjudication="Reviewed log.")
    return labels


class FakeModel:
    """Arm B stand-in: names the last log line as the cause."""

    def configuration(self) -> dict:
        return {"provider": "fake", "model": "fake-1", "trials": 3}

    def __call__(self, case: dict) -> Diagnosis:
        job = case["failing_attempt"]["jobs"][0]
        lines = job["log"].splitlines()
        result = Diagnosis(cause=lines[-1], confidence="strong", localized_job_id=job["github_job_id"],
                           provider_cost_usd=0.001)
        result.claims.append({"text": lines[-1], "kind": "CAUSAL", "strength": "strong",
                              "citations": [{"job_id": job["github_job_id"], "line_start": len(lines),
                                             "line_end": len(lines)}]})
        return result


class EvalProtocolTests(unittest.TestCase):
    def test_build_freeze_roundtrip_detects_tampering(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "freeze"
            manifest = freeze_build(root, label="test")
            self.assertEqual(verify_build(root)["freeze_sha256"], manifest["freeze_sha256"])
            self.assertIn("traceroot/core.py", manifest["files"])
            (root / "traceroot" / "core.py").write_text("# changed", encoding="utf-8")
            with self.assertRaises(InputError):
                verify_build(root)
            with self.assertRaises(InputError):
                freeze_build(root, label="again")

    def test_splits_keep_repositories_together_and_force_rule_sources_to_development(self):
        snapshot = make_snapshot(10, 3)
        labels = fill_labels(snapshot)
        registry = {"schema_version": 1, "rules": [
            {"rule_id": "r", "provenance": "PRE_FREEZE", "sources": [{"repository": "owner3/repo3"}]}]}
        split = assign_splits(snapshot, labels, held_out_fraction=0.5, seed="s", registry=registry)
        by_repo = {}
        for label in split["labels"]:
            repo = label["case_id"].split(":")[0]
            by_repo.setdefault(repo, set()).add(label["split"])
        self.assertTrue(all(len(splits) == 1 for splits in by_repo.values()))
        self.assertEqual(by_repo["4"], {"development"})
        self.assertIn({"held_out"}, by_repo.values())
        self.assertEqual(split, assign_splits(snapshot, labels, held_out_fraction=0.5, seed="s", registry=registry))

    def test_held_out_window_excludes_repositories_with_runs_before_the_rule_freeze(self):
        snapshot = make_snapshot(4, 2)
        snapshot["cases"][0]["failing_attempt"]["run_started_at"] = "2026-11-01T00:00:00Z"
        split = assign_splits(snapshot, fill_labels(snapshot), held_out_fraction=0.9, seed="s",
                              held_out_after=RULE_FREEZE)
        first_repo = [l["split"] for l in split["labels"] if l["case_id"].startswith("1:")]
        self.assertEqual(set(first_repo), {"development"})

    def test_contamination_check_flags_rule_source_and_pre_freeze_held_out_cases(self):
        snapshot = make_snapshot(2, 1)
        labels = fill_labels(snapshot)
        for label in labels["labels"]:
            label["split"] = "held_out"
        registry = {"schema_version": 1, "rules": [
            {"rule_id": "a", "provenance": "PRE_FREEZE_UNRECORDED", "sources": []},
            {"rule_id": "b", "provenance": "PRE_FREEZE", "sources": [{"repository": "OWNER0/repo0"}]}]}
        result = check_contamination(labels, snapshot, registry, rule_freeze_time=RULE_FREEZE)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["held_out_from_rule_sources"], ["1:1000:1"])
        clean = {"schema_version": 1, "rules": [registry["rules"][0]]}
        self.assertEqual(check_contamination(labels, snapshot, clean, rule_freeze_time=None)["status"], "UNVERIFIED")
        self.assertEqual(check_contamination(labels, snapshot, clean, rule_freeze_time=RULE_FREEZE)["status"], "PASS")

    def test_merge_reviews_marks_disagreements_disputed_and_blocks_freeze_until_adjudicated(self):
        snapshot = make_snapshot(2, 2)
        first = fill_labels(snapshot, reviewer="alice")
        second = fill_labels(snapshot, reviewer="bob")
        second["labels"][1]["category"] = "flaky_test"
        second["labels"][1]["accepted_causes"] = ["something else"]
        merged = merge_reviews(first, second)
        self.assertEqual(merged["agreement"]["disagreements"], 1)
        disputed = merged["labels"][1]
        self.assertTrue(disputed["disputed"])
        self.assertEqual(set(disputed["review_disagreement"]), {"category", "accepted_causes"})
        self.assertEqual(disputed["reviewers"], ["alice", "bob"])
        for label in merged["labels"]:
            label["split"] = "development"
        with self.assertRaises(InputError):
            freeze(snapshot, {k: merged[k] for k in ("schema_version", "snapshot_sha256", "labels")})
        self.assertAlmostEqual(cohen_kappa([("a", "a"), ("b", "b")]), 1.0)

    def test_full_development_workflow_review_and_gates(self):
        snapshot = make_snapshot(12, 2)
        labels = assign_splits(snapshot, fill_labels(snapshot), held_out_fraction=0.5, seed="dev")
        corpus = freeze(snapshot, labels)
        composition = corpus_composition(corpus)
        self.assertFalse(composition["held_out_ready"])
        self.assertEqual(set(composition["held_out_shortfall"]), set(HELD_OUT_MINIMUMS))

        protocol = freeze_protocol(corpus=corpus, build_freeze_sha256="b" * 64, model="fake-1")
        verify_protocol(protocol)
        tampered = {**protocol, "thresholds": {**protocol["thresholds"], "max_false_confidence": 0.5}}
        with self.assertRaises(InputError):
            verify_protocol(tampered)

        scorecard = run_benchmark(corpus, "development", FakeModel(), compute_per_hour=0.0, max_model_calls=999)
        gates = evaluate_gates(scorecard, protocol)
        statuses = {gate["gate"]: gate["status"] for gate in gates["gates"]}
        self.assertEqual(statuses["P1 — Passing-run value"], "FAIL")  # development split
        self.assertIn(statuses["P0 — Evidence integrity"], {"PENDING", "FAIL"})

        sheet, key = export_review_sheet(scorecard, corpus)
        self.assertTrue(sheet["items"])
        self.assertNotIn("arm", json.dumps(sheet["items"][0]))
        for item in sheet["items"]:
            item["claim_supported"] = True
            if item["is_top_cause"]:
                item["semantic_correct"] = True
        reviewed = apply_review(scorecard, sheet, key)
        self.assertEqual(reviewed["release_review"], "SEMANTIC_REVIEW_APPLIED")
        self.assertIn("C_vs_B", reviewed["reviewed_paired"])
        self.assertEqual(reviewed["reviewed_metrics"]["B"]["claims_unjudged"], 0)
        with self.assertRaises(InputError):
            apply_review({**scorecard, "split": "x"}, sheet, key)

        with self.assertRaises(InputError):
            compare_builds(scorecard, {**scorecard, "corpus_sha256": "other"})
        same = compare_builds(scorecard, scorecard)
        self.assertEqual(same["recommendation"], "REJECT")

    def test_holdout_requires_minimums_and_opens_once(self):
        snapshot = make_snapshot(70, 1, started="2026-12-11T00:00:00Z")
        labels = fill_labels(snapshot, unresolved_every=3)
        for index, label in enumerate(labels["labels"]):
            label["split"] = "held_out" if index < 66 else "development"
        repo_eligible = 0
        for label in labels["labels"]:
            if label["split"] == "held_out" and label["ground_truth"] != "unresolved" and repo_eligible < 30:
                case = next(c for c in snapshot["cases"] if c["case_id"] == label["case_id"])
                case["candidate_attempts"] = [{"github_run_id": 1, "jobs": [
                    {"github_job_id": 1, "conclusion": "success"}]}]
                label["baseline_eligible"] = True
                repo_eligible += 1
        labels["snapshot_sha256"] = label_template(snapshot)["snapshot_sha256"]
        corpus = freeze(snapshot, labels)
        self.assertTrue(corpus_composition(corpus)["held_out_ready"])
        protocol = freeze_protocol(corpus=corpus, build_freeze_sha256="b" * 64, model=None)
        with tempfile.TemporaryDirectory() as directory:
            ledger = Path(directory) / "ledger.json"
            authorize_holdout(corpus, protocol, ledger)
            with self.assertRaises(InputError):
                authorize_holdout(corpus, protocol, ledger)
            authorize_holdout(corpus, protocol, ledger, new_cohort=True)
            self.assertEqual(len(json.loads(ledger.read_text())["openings"]), 2)

    def test_cached_collection_client_resumes_from_redacted_cache(self):
        class Client:
            calls = 0

            def collect_attempt(self, owner, repo, run_id, attempt, **kwargs):
                Client.calls += 1
                return {"log": "token=ghp_abcdefghijklmnopqrstuvwxyzABCDEFGHIJ", "run": run_id}

            def require_public_repository(self, owner, repo):
                return {"id": 1}

        with tempfile.TemporaryDirectory() as directory:
            cached = CachedCollectionClient(Client(), Path(directory))
            first = cached.collect_attempt("Owner", "Repo", 5, 1, public_benchmark=True)
            second = cached.collect_attempt("owner", "repo", 5, 1, public_benchmark=True)
            self.assertEqual(Client.calls, 1)
            self.assertEqual(first, second)
            self.assertNotIn("ghp_abcdefghijklmnopqrstuvwxyz", json.dumps(first))
            self.assertEqual(cached.require_public_repository("o", "r"), {"id": 1})

    def test_rule_registry_covers_every_mechanism_rule_in_code(self):
        root = Path(__file__).resolve().parent.parent
        registry = json.loads((root / "fixtures" / "eval" / "rule_sources.json").read_text(encoding="utf-8"))
        registered = {rule["rule_id"] for rule in registry["rules"]}
        import re
        found = set()
        for path in (root / "traceroot").glob("*.py"):
            found |= set(re.findall(r'Mechanism\(\s*"([a-z0-9-]+)"', path.read_text(encoding="utf-8")))
        self.assertIn("timed-step-diagnostic", found)
        self.assertEqual(found - registered, set(), "Register new rules with their development-case provenance")
        for rule in registry["rules"]:
            if rule["provenance"] == "DEVELOPMENT_SPLIT":
                self.assertTrue(rule["sources"], rule["rule_id"])

    def test_eval_cli_verify_build_and_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "f"
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(eval_main(["freeze-build", str(root), "--label", "x"]), 0)
                self.assertEqual(eval_main(["verify-build", str(root)]), 0)
            self.assertIn("freeze_sha256", out.getvalue())
            self.assertEqual(eval_main(["verify-build", str(Path(directory) / "missing")]), 2)


if __name__ == "__main__":
    unittest.main()
