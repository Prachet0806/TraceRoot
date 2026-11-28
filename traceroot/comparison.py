"""Conservative, deterministic baseline selection for supported push jobs.

Inputs are verified metadata supplied by a collector. This module never infers
ancestry from timestamps and does not promote a selected baseline to a cause.
"""

from __future__ import annotations

from typing import Any

from .core import InputError


ALGORITHM_VERSION = "push-baseline-1"
MAX_CANDIDATES = 500
SHORTLIST_SIZE = 5
REQUIRED_DOMAINS = {
    "IMPORT_OR_INSTALL": ("runtime", "dependencies", "source"),
    "TEST_ASSERTION": ("source", "tests"),
    "WORKFLOW_STEP": ("workflow", "actions", "runner"),
    "UNKNOWN_MECHANISM": (),
}


def _positive(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def decide_baseline(failing: dict[str, Any], candidates: list[dict[str, Any]],
                    mechanism: str = "UNKNOWN_MECHANISM") -> dict[str, Any]:
    """Return an auditable decision, including every candidate's gate outcome.

    A candidate's `ancestry` must come from a complete GitHub compare result:
    {"status": "BEHIND", "behind_by": N} or another explicit status.
    `observed_domains` names domains present on both sides of the comparison.
    """
    if not isinstance(failing, dict) or not isinstance(candidates, list):
        raise InputError("Invalid baseline input")
    if len(candidates) > MAX_CANDIDATES:
        raise InputError("Too many baseline candidates")
    if mechanism not in REQUIRED_DOMAINS:
        raise InputError("Unsupported failure mechanism")
    if not _positive(failing.get("job_id")) or not _positive(failing.get("repository_id")):
        raise InputError("Invalid failing job identity")
    required = set(REQUIRED_DOMAINS[mechanism])
    examined: list[dict[str, Any]] = []
    eligible: list[tuple[dict[str, Any], int]] = []
    same_sha: list[int] = []
    for candidate in candidates:
        if not isinstance(candidate, dict) or not _positive(candidate.get("job_id")):
            raise InputError("Invalid candidate job identity")
        reasons: list[str] = []
        if candidate["job_id"] == failing["job_id"]:
            reasons.append("SAME_JOB")
        if candidate.get("repository_id") != failing.get("repository_id"):
            reasons.append("DIFFERENT_REPOSITORY")
        if candidate.get("workflow_id") != failing.get("workflow_id"):
            reasons.append("DIFFERENT_WORKFLOW")
        if failing.get("event_type") != "push" or candidate.get("event_type") != "push":
            reasons.append("UNSUPPORTED_EVENT_CONTEXT")
        if candidate.get("branch") != failing.get("branch"):
            reasons.append("DIFFERENT_BRANCH")
        if candidate.get("job_identity") != failing.get("job_identity"):
            reasons.append("DIFFERENT_JOB_IDENTITY")
        if candidate.get("matrix_signature") != failing.get("matrix_signature"):
            reasons.append("DIFFERENT_MATRIX")
        if candidate.get("conclusion") != "success":
            reasons.append("NOT_SUCCESSFUL")
        if (candidate.get("checkout_status") != "INSTRUMENTED_CHECKOUT" or
                failing.get("checkout_status") != "INSTRUMENTED_CHECKOUT"):
            reasons.append("CHECKOUT_UNVERIFIED")
        failing_sha = failing.get("checked_out_sha")
        candidate_sha = candidate.get("checked_out_sha")
        if not isinstance(failing_sha, str) or not isinstance(candidate_sha, str):
            reasons.append("CHECKOUT_SHA_MISSING")
        elif candidate_sha == failing_sha:
            if (candidate.get("repository_id") == failing.get("repository_id") and
                    candidate.get("workflow_id") == failing.get("workflow_id") and
                    candidate.get("event_type") == failing.get("event_type") == "push" and
                    candidate.get("branch") == failing.get("branch") and
                    candidate.get("job_identity") == failing.get("job_identity") and
                    candidate.get("matrix_signature") == failing.get("matrix_signature") and
                    candidate.get("conclusion") == "success" and
                    candidate.get("checkout_status") == "INSTRUMENTED_CHECKOUT" and
                    failing.get("checkout_status") == "INSTRUMENTED_CHECKOUT"):
                same_sha.append(candidate["job_id"])
            reasons.append("SAME_SHA_SEPARATE_PATH")
        ancestry = candidate.get("ancestry")
        if not isinstance(ancestry, dict) or ancestry.get("status") != "BEHIND":
            reasons.append("ANCESTRY_UNKNOWN_OR_INELIGIBLE")
            distance = None
        else:
            distance = ancestry.get("behind_by")
            if not _positive(distance):
                reasons.append("ANCESTRY_DISTANCE_INVALID")
        result = {"job_id": candidate["job_id"], "eligible": not reasons,
                  "reasons": reasons, "behind_by": distance}
        examined.append(result)
        if not reasons:
            eligible.append((candidate, distance))
    eligible.sort(key=lambda pair: (pair[1], -int(pair[0].get("completed_at_epoch", 0)),
                                    pair[0]["job_id"]))
    shortlist = eligible[:SHORTLIST_SIZE]
    ranking = []
    for candidate, distance in shortlist:
        observed = candidate.get("observed_domains")
        observed_set = set(observed) if isinstance(observed, list) else set()
        matched = sorted(required & observed_set)
        missing = sorted(required - observed_set)
        ranking.append({"job_id": candidate["job_id"], "behind_by": distance,
                        "observed_required_domains": matched, "missing_required_domains": missing,
                        "observed_count": len(matched),
                        "completed_at_epoch": int(candidate.get("completed_at_epoch", 0))})
    ranking.sort(key=lambda item: (-item["observed_count"], item["behind_by"],
                                   -item["completed_at_epoch"], item["job_id"]))
    base = {"algorithm_version": ALGORITHM_VERSION, "failed_job_id": failing["job_id"],
            "mechanism": mechanism, "required_domains": sorted(required),
            "examined": examined, "shortlist": ranking, "same_sha_job_ids": sorted(set(same_sha))}
    if not eligible:
        return {**base, "status": "NO_ELIGIBLE_BASELINE", "selected_job_id": None}
    if required and ranking[0]["observed_count"] == 0:
        return {**base, "status": "NO_COMPARABLE_BASELINE", "selected_job_id": None}
    chosen = ranking[0]
    return {**base, "status": "FULL_COMPARABILITY" if required and not chosen["missing_required_domains"]
            else "LIMITED_COMPARABILITY", "selected_job_id": chosen["job_id"],
            "missing_required_domains": chosen["missing_required_domains"]}
