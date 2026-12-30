"""Conservative, deterministic baseline selection for supported push jobs.

Inputs are verified metadata supplied by a collector. This module never infers
ancestry from timestamps and does not promote a selected baseline to a cause.
"""

from __future__ import annotations

import json
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

from .core import REDACTION_VERSION, InputError, _connect, _digest, record_audit_event, redact_structure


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


COMPARISON_DOMAINS = (
    "runtime",
    "declared_dependencies",
    "installed_dependencies",
    "runner",
    "actions",
    "services",
    "workflow_config",
    "test_outcomes",
)


def evaluate_domain_comparison(failing_env: dict[str, Any], candidate_env: dict[str, Any]) -> dict[str, Any]:
    """Compare domains between failing and candidate jobs without conflating declared and installed."""
    domains: dict[str, dict[str, Any]] = {}
    for domain in COMPARISON_DOMAINS:
        left = failing_env.get(domain)
        right = candidate_env.get(domain)
        if left is None or right is None:
            domains[domain] = {"status": "UNKNOWN", "left": left, "right": right}
        elif left == right:
            domains[domain] = {"status": "MATCH", "left": left, "right": right}
        else:
            domains[domain] = {"status": "DIFFERENT", "left": left, "right": right}
    return domains


def _comparison_citation(conn, comparison_id: str, side: str, row, ancestry: dict | None,
                         now: int) -> dict[str, Any]:
    facts = {name: row[name] for name in (
        "github_job_id", "github_run_id", "attempt_number", "workflow_id", "job_identity", "name",
        "matrix_signature", "event_type", "branch", "conclusion", "checkout_status",
        "checked_out_sha", "completed_at_epoch",
    )}
    environment = json.loads(row["environment_json"]) if row["environment_json"] else {}
    facts["observed_domains"] = {name: environment[name] for name in COMPARISON_DOMAINS
                                 if environment.get(name) is not None}
    if ancestry is not None:
        facts["ancestry_to_failed_checkout"] = ancestry
    for name, value in facts["observed_domains"].items():
        encoded = json.dumps(value, sort_keys=True, ensure_ascii=True)
        if len(encoded) > 4000:
            facts["observed_domains"][name] = {
                "representation": "canonical-json-sha256", "sha256": _digest(encoded),
            }
    text = json.dumps(redact_structure(facts), sort_keys=True, indent=2)
    evidence_id, span_id = str(uuid.uuid4()), str(uuid.uuid4())
    content_hash, final_line = _digest(text), len(text.splitlines())
    conn.execute("""INSERT INTO evidence_version
        (id,job_id,canonical_redacted_text,content_hash,redaction_version,parser_version,
         source_kind,availability,lineage_root,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (evidence_id, row["id"], text, content_hash, REDACTION_VERSION, ALGORITHM_VERSION,
         "COMPARISON_INPUT", "AVAILABLE", evidence_id, now))
    conn.execute("INSERT INTO evidence_span VALUES (?,?,?,?,?)",
                 (span_id, evidence_id, 1, final_line, content_hash))
    link = {"evidence_version_id": evidence_id, "content_hash": content_hash, "span_id": span_id,
            "job_id": row["github_job_id"], "side": side, "source_kind": "COMPARISON_INPUT",
            "span": {"line_start": 1, "line_end": final_line}, "relationship": "SUPPORTS",
            "lineage_root": evidence_id, "availability": "AVAILABLE"}
    conn.execute("INSERT INTO comparison_citation VALUES (?,?,?)",
                 (comparison_id, side, json.dumps(link, sort_keys=True)))
    return link


def run_baseline_comparison(db_path: str | Path, repository_id: int, run_id: int, attempt: int, *,
                            mechanism: str = "UNKNOWN_MECHANISM",
                            compare_fn: Callable[[str, str], dict[str, Any]] | None = None,
                            failed_github_job_id: int | None = None) -> dict[str, Any]:
    """Acquire historical candidates from DB, verify ancestry, decide baseline, and persist results."""
    now = int(time.time())
    with closing(_connect(db_path)) as conn, conn:
        if failed_github_job_id is not None:
            failing_row = conn.execute("""SELECT * FROM job_execution
                WHERE repository_id=? AND github_run_id=? AND attempt_number=? AND github_job_id=?""",
                (repository_id, run_id, attempt, failed_github_job_id)).fetchone()
        else:
            failing_row = conn.execute("""SELECT * FROM job_execution
                WHERE repository_id=? AND github_run_id=? AND attempt_number=?
                AND conclusion IN ('failure', 'timed_out')
                ORDER BY github_job_id LIMIT 1""", (repository_id, run_id, attempt)).fetchone()
        if failing_row is None:
            raise InputError("Failing job not found for comparison")

        def _row_to_candidate(row: Any) -> dict[str, Any]:
            env = json.loads(row["environment_json"]) if row["environment_json"] else {}
            observed_domains = [k for k, v in env.items() if v is not None]
            if row["checked_out_sha"]:
                observed_domains.append("source")
            return {
                "job_id": row["github_job_id"],
                "repository_id": row["repository_id"],
                "workflow_id": row["workflow_id"],
                "event_type": row["event_type"],
                "branch": row["branch"],
                "job_identity": row["job_identity"] or row["name"],
                "matrix_signature": row["matrix_signature"] or "",
                "conclusion": row["conclusion"],
                "checkout_status": row["checkout_status"],
                "checked_out_sha": row["checked_out_sha"],
                "completed_at_epoch": row["completed_at_epoch"] or 0,
                "observed_domains": sorted(set(observed_domains)),
                "environment": env,
            }

        failing = _row_to_candidate(failing_row)
        cand_rows = conn.execute("""SELECT * FROM job_execution
            WHERE repository_id=? AND NOT (github_run_id=? AND attempt_number=?)
            ORDER BY completed_at_epoch DESC, github_job_id ASC LIMIT ?""",
            (repository_id, run_id, attempt, MAX_CANDIDATES)).fetchall()
        candidates: list[dict[str, Any]] = []
        cand_envs: dict[int, dict[str, Any]] = {}
        for row in cand_rows:
            cand = _row_to_candidate(row)
            if (compare_fn is not None and cand["conclusion"] == "success"
                    and all(cand[key] == failing[key] for key in
                            ("workflow_id", "branch", "job_identity", "matrix_signature"))
                    and failing.get("checkout_status") == "INSTRUMENTED_CHECKOUT"
                    and cand.get("checkout_status") == "INSTRUMENTED_CHECKOUT"
                    and failing.get("checked_out_sha") and cand.get("checked_out_sha")
                    and cand["checked_out_sha"] != failing["checked_out_sha"]):
                cand["ancestry"] = compare_fn(cand["checked_out_sha"], failing["checked_out_sha"])
            else:
                cand["ancestry"] = {"status": "UNKNOWN"}
            cand_envs[cand["job_id"]] = cand.pop("environment")
            candidates.append(cand)

        decision = decide_baseline(failing, candidates, mechanism=mechanism)
        decision_id = str(uuid.uuid4())
        conn.execute("""INSERT INTO baseline_decision VALUES (?,?,?,?,?,?,?,?,?)""",
                     (decision_id, repository_id, failing["job_id"], ALGORITHM_VERSION,
                      mechanism, decision["status"], decision["selected_job_id"],
                      json.dumps(decision, sort_keys=True), now))
        selected_id = decision["selected_job_id"]
        domains = (evaluate_domain_comparison(failing["environment"], cand_envs[selected_id])
                   if selected_id is not None and selected_id in cand_envs else {})
        comp_id = str(uuid.uuid4())
        conn.execute("""INSERT INTO comparison_result VALUES (?,?,?,?,?,?,?,?)""",
                     (comp_id, decision_id, failing["job_id"], selected_id,
                      ALGORITHM_VERSION, json.dumps(domains, sort_keys=True),
                      json.dumps([], sort_keys=True), now))
        evidence_links = []
        if selected_id is not None:
            passing_row = next(row for row in cand_rows if row["github_job_id"] == selected_id)
            passing = next(item for item in candidates if item["job_id"] == selected_id)
            evidence_links = [
                _comparison_citation(conn, comp_id, "failing", failing_row, None, now),
                _comparison_citation(conn, comp_id, "passing", passing_row, passing["ancestry"], now),
            ]
        record_audit_event(conn, repository_id, "BASELINE_DECIDED", ALGORITHM_VERSION,
                           decision_id, {"status": decision["status"], "selected_job_id": selected_id})
        return {"baseline_decision_id": decision_id, "comparison_result_id": comp_id,
                "decision": decision, "domains": domains, "evidence_links": evidence_links}
