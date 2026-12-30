"""Run the causal-rule counterexample corpus against the claim verifier.

``STRONGLY_SUPPORTED`` stays disabled until (1) every case passes with strong support
requested and (2) the review record lists approving reviewers for the exact rule
version and corpus hash. Neither condition changes ``verify_claims`` by itself; the
report tells a reviewer whether the gate *could* be opened.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any, Callable

from .diagnosis import VERIFICATION_RULE_VERSION, verify_claims
from .eval_corpus import digest

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CORPUS = ROOT / "fixtures" / "counterexamples" / "causal_rule_v0.json"
DEFAULT_REVIEW = ROOT / "fixtures" / "counterexamples" / "strong_gate_review.json"


def _rank(order: list[str], strength: str) -> int:
    return order.index(strength) if strength in order else -1


def run_counterexamples(corpus: dict, verifier: Callable[..., dict] = verify_claims) -> dict:
    order = corpus["strength_order"]
    accepted = set(inspect.signature(verifier).parameters)
    results = []
    for case in corpus["cases"]:
        failures = []
        for allow_strong in (False, True):
            arguments = {key: value for key, value in case["input"].items() if key != "report" and key in accepted}
            ignored = sorted(set(case["input"]) - accepted - {"report"})
            output = verifier(case["input"]["report"], allow_strong_causal=allow_strong, **arguments)
            disposition = output["disposition"]
            strengths = [claim["strength"] for claim in output["claims"] if claim["claim_type"] == "CAUSAL"]
            highest = max((_rank(order, s) for s in strengths + [disposition]), default=-1)
            if not allow_strong and disposition != case["expected_disposition_v0"]:
                failures.append(f"disposition {disposition}, expected {case['expected_disposition_v0']}")
            if highest > _rank(order, case["max_strength_any_rule"]):
                failures.append(f"strength above {case['max_strength_any_rule']} (allow_strong={allow_strong})")
            observational = sum(claim["claim_type"] == "OBSERVATIONAL" for claim in output["claims"])
            if observational != case["expected_observational_claims"]:
                failures.append(f"{observational} observational claims, expected "
                                f"{case['expected_observational_claims']}")
            comparative = any(claim["claim_type"] == "COMPARATIVE" for claim in output["claims"])
            if comparative and not case["input"].get("comparison_links"):
                failures.append("comparative claim published without comparison citations")
        results.append({"case_id": case["case_id"], "passed": not failures, "failures": failures,
                        "disposition": disposition, "ignored_inputs": ignored})
    return {"rule_version": VERIFICATION_RULE_VERSION, "corpus_sha256": digest(corpus),
            "cases": len(results), "passed": sum(r["passed"] for r in results),
            "all_passed": all(r["passed"] for r in results), "results": results}


def strong_gate_status(run: dict, review: dict) -> dict:
    """Return OPENABLE only when the corpus passes and reviewers approved this exact rule and corpus."""
    approved = (review.get("decision") == "APPROVED" and len(set(review.get("reviewers", []))) >= 2
                and review.get("rule_version") == run["rule_version"]
                and review.get("corpus_sha256") == run["corpus_sha256"])
    reasons = []
    if not run["all_passed"]:
        reasons.append(f"{run['cases'] - run['passed']} counterexample(s) fail")
    if not approved:
        reasons.append("no approving review for this rule version and corpus hash")
    reasons.append("verify_claims has no reviewed discriminator rule; STRONGLY_SUPPORTED is not implemented")
    return {"status": "CLOSED", "reasons": reasons}


def main() -> None:  # pragma: no cover - thin wrapper
    corpus = json.loads(DEFAULT_CORPUS.read_text(encoding="utf-8"))
    review = json.loads(DEFAULT_REVIEW.read_text(encoding="utf-8"))
    run = run_counterexamples(corpus)
    print(json.dumps({**{k: v for k, v in run.items() if k != "results"},
                      "failing": [r for r in run["results"] if not r["passed"]],
                      "strong_gate": strong_gate_status(run, review)}, indent=2))


if __name__ == "__main__":  # pragma: no cover
    main()
