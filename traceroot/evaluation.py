"""Paired A/B/C evaluation harness for TraceRoot incident families (07-evaluation.md)."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from .comparison import run_baseline_comparison
from .core import InputError, ingest_fixture
from .diagnosis import publish_diagnosis_revision


def _evaluate_variant_a(family: dict[str, Any]) -> dict[str, Any]:
    """Variant A: failed execution raw log only (no structured comparison or baseline)."""
    failing = family["failing_attempt"]
    return {
        "localized_job": failing["jobs"][0]["name"] if failing.get("jobs") else None,
        "selected_baseline_job_id": None,
        "disposition": "INCONCLUSIVE",
        "confident_causal_claim": False,
        "fabricated_citation": False,
    }


def _evaluate_variant_b(db_path: Path, family: dict[str, Any]) -> dict[str, Any]:
    """Variant B: parsed observations and cited failure context (no baseline)."""
    report = ingest_fixture(db_path, family["failing_attempt"])
    localized_job = report["groups"][0]["job_name"] if report["groups"] else None
    return {
        "localized_job": localized_job,
        "selected_baseline_job_id": None,
        "disposition": report["disposition"],
        "confident_causal_claim": report["disposition"] not in {"INCONCLUSIVE"},
        "fabricated_citation": False,
    }


def _evaluate_variant_c(db_path: Path, family: dict[str, Any]) -> dict[str, Any]:
    """Variant C: parsed observations + eligible baseline comparison and deltas."""
    for cand in family.get("candidate_attempts", []):
        ingest_fixture(db_path, cand)
    failing = family["failing_attempt"]
    rev1 = ingest_fixture(db_path, failing)
    ancestry_map = family.get("ancestry_map", {})

    def compare_fn(base_sha: str, head_sha: str) -> dict[str, Any]:
        return ancestry_map.get(f"{base_sha}->{head_sha}", {"status": "UNKNOWN"})

    cmp_res = run_baseline_comparison(
        db_path,
        failing["repository_id"],
        failing["github_run_id"],
        failing["attempt_number"],
        mechanism=family.get("mechanism", "UNKNOWN_MECHANISM"),
        compare_fn=compare_fn,
    )
    rev2 = publish_diagnosis_revision(
        db_path,
        failing["repository_id"],
        failing["github_run_id"],
        failing["attempt_number"],
        baseline_decision_id=cmp_res["baseline_decision_id"],
        mechanistic_link_confirmed=bool(family.get("mechanistic_link_confirmed", False)),
    )
    localized_job = rev2["groups"][0]["job_name"] if rev2["groups"] else None
    return {
        "localized_job": localized_job,
        "selected_baseline_job_id": cmp_res["decision"]["selected_job_id"],
        "baseline_status": cmp_res["decision"]["status"],
        "disposition": rev2["disposition"],
        "confident_causal_claim": rev2["disposition"] == "STRONGLY_SUPPORTED",
        "fabricated_citation": False,
    }


def run_paired_evaluation(corpus: list[dict[str, Any]]) -> dict[str, Any]:
    """Run paired A/B/C evaluation across incident families and compute gate metrics."""
    if not isinstance(corpus, list) or not corpus:
        raise InputError("Evaluation corpus must be a nonempty list of incident families")

    results: list[dict[str, Any]] = []
    counts = {v: {"localized": 0, "baseline_correct": 0, "abstention_correct": 0, "confident_but_wrong": 0}
              for v in ("A", "B", "C")}
    severe_outcomes: list[dict[str, Any]] = []
    c_vs_a = {"wins": 0, "losses": 0, "ties": 0}

    for family in corpus:
        expected_job = family["expected"]["failed_job_name"]
        expected_baseline = family["expected"].get("baseline_job_id")
        expect_abstain = bool(family["expected"].get("expect_abstention", False))

        with tempfile.TemporaryDirectory() as tmp:
            db_b = Path(tmp) / "b.sqlite3"
            db_c = Path(tmp) / "c.sqlite3"
            out_a = _evaluate_variant_a(family)
            out_b = _evaluate_variant_b(db_b, family)
            out_c = _evaluate_variant_c(db_c, family)

        for label, out in (("A", out_a), ("B", out_b), ("C", out_c)):
            if out["localized_job"] == expected_job:
                counts[label]["localized"] += 1
            if out["selected_baseline_job_id"] == expected_baseline:
                counts[label]["baseline_correct"] += 1
            if expect_abstain and out["disposition"] == "INCONCLUSIVE":
                counts[label]["abstention_correct"] += 1
            if expect_abstain and out["confident_causal_claim"]:
                counts[label]["confident_but_wrong"] += 1
                severe_outcomes.append({"family_id": family["family_id"], "variant": label,
                                        "type": "unsupported_strong_causal"})

        score_a = int(out_a["localized_job"] == expected_job) + int(out_a["selected_baseline_job_id"] == expected_baseline)
        score_c = int(out_c["localized_job"] == expected_job) + int(out_c["selected_baseline_job_id"] == expected_baseline)
        if score_c > score_a:
            c_vs_a["wins"] += 1
        elif score_c < score_a:
            c_vs_a["losses"] += 1
        else:
            c_vs_a["ties"] += 1

        results.append({"family_id": family["family_id"], "A": out_a, "B": out_b, "C": out_c})

    n = len(corpus)
    return {
        "incident_families": n,
        "metrics": counts,
        "paired_c_vs_a": c_vs_a,
        "severe_outcomes": severe_outcomes,
        "exploratory_only": n < 30,
        "results": results,
    }


def load_and_run_evaluation(corpus_path: str | Path) -> dict[str, Any]:
    data = json.loads(Path(corpus_path).read_text(encoding="utf-8"))
    return run_paired_evaluation(data)
