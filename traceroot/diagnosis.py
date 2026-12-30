"""Claim-verification engine, confound enumeration, and diagnosis revisions."""

from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

from .core import InputError, _connect, _digest, _failure_claims, _record_diagnosis_evidence, _store_claim, record_audit_event
from .failure_reasoning import VERSION as REASONING_VERSION
from .direct_diagnosis import RULE_VERSION


VERIFICATION_RULE_VERSION = "v0-rules-2"
ALTERNATIVE_CATEGORIES = (
    "source",
    "dependency",
    "runner",
    "workflow",
    "external_service",
    "flaky_intermittent",
)


def _independent_lineages(links: list[dict[str, Any]]) -> int:
    roots = {link.get("lineage_root") or link.get("evidence_version_id") for link in links}
    return len({r for r in roots if r})


def enumerate_confounds(domains: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Classify observed co-changes in a comparison interval; missing history is UNKNOWN."""
    if not domains:
        return [{"domain": "history", "status": "UNKNOWN",
                 "reason": "No baseline comparison available"}]
    confounds: list[dict[str, Any]] = []
    for domain, detail in sorted(domains.items()):
        status = detail.get("status", "UNKNOWN")
        if status == "DIFFERENT":
            confounds.append({"domain": domain, "status": "RELEVANT",
                              "reason": f"{domain} differs between candidate and failing job"})
        elif status == "UNKNOWN":
            confounds.append({"domain": domain, "status": "UNKNOWN",
                              "reason": f"{domain} evidence missing on one or both sides"})
    return confounds


def verify_claims(report: dict[str, Any], *,
                  baseline_decision: dict[str, Any] | None = None,
                  domains: dict[str, Any] | None = None,
                  mechanistic_link_confirmed: bool = False,
                  allow_strong_causal: bool = False,
                  direct_claim: dict[str, Any] | None = None,
                  comparison_links: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Apply Publication Rule v0 to produce verified claims, confounds, and disposition."""
    claims = [direct_claim] if direct_claim is not None else []
    invalidated = set(report.get("invalidated_evidence_ids", []))
    limitations = list(report.get("limitations", []))
    confounds = enumerate_confounds(domains)
    alternatives = list(ALTERNATIVE_CATEGORIES)

    # 1. Factual observational claims from cited observations
    for group in report.get("groups", []):
        for obs in group.get("observations", []):
            cit = obs["citation"]
            if cit["evidence_version_id"] in invalidated:
                continue
            claims.append({
                "claim_id": str(uuid.uuid4()),
                "claim_type": "OBSERVATIONAL",
                "text": f"{obs['error_class']}: {obs['message']} in job {group['job_name']}",
                "strength": "FACTUAL",
                "evidence_links": [{
                    "evidence_version_id": cit["evidence_version_id"],
                    "span": {"line_start": cit["line_start"], "line_end": cit["line_end"]},
                    "relationship": "SUPPORTS",
                    "lineage_root": cit["evidence_version_id"],
                    "availability": "AVAILABLE",
                }],
                "limitations": [],
            })

    # 2. Comparative claim if an eligible baseline was selected
    if baseline_decision and baseline_decision.get("selected_job_id") is not None and comparison_links:
        changed = [c["domain"] for c in confounds if c["status"] == "RELEVANT"]
        unknowns = [c["domain"] for c in confounds if c["status"] == "UNKNOWN"]
        claims.append({
            "claim_id": str(uuid.uuid4()),
            "claim_type": "COMPARATIVE",
            "text": (f"Compared failing job {baseline_decision['failed_job_id']} against passing job "
                     f"{baseline_decision['selected_job_id']}. "
                     + (f"Recorded differences: {', '.join(changed)}." if changed else
                        "No differences established in the observed domains.")),
            "strength": "FACTUAL",
            "evidence_links": comparison_links,
            "limitations": ([f"Unknown domains: {', '.join(unknowns)}"] if unknowns else []),
        })

    # 3. Causal claim evaluation (Rule v0)
    relevant_confounds = [c for c in confounds if c["status"] == "RELEVANT"]
    unknown_confounds = [c for c in confounds if c["status"] == "UNKNOWN"]
    has_baseline = bool(baseline_decision and baseline_decision.get("selected_job_id") is not None)
    has_full_comparability = bool(baseline_decision and baseline_decision.get("status") == "FULL_COMPARABILITY")
    same_sha_present = bool(baseline_decision and baseline_decision.get("same_sha_job_ids"))

    if (has_baseline and comparison_links and has_full_comparability and mechanistic_link_confirmed
            and not same_sha_present and len(relevant_confounds) <= 1 and not unknown_confounds):
        strength = "SUPPORTED_WITH_LIMITATIONS"
        if allow_strong_causal:
            # STRONGLY_SUPPORTED remains gated off unless explicitly enabled and independent corroboration exists
            strength = "SUPPORTED_WITH_LIMITATIONS"
        disposition = "SUPPORTED_WITH_LIMITATIONS"
        claims.append({
            "claim_id": str(uuid.uuid4()),
            "claim_type": "CAUSAL",
            "text": "Observed failure is consistent with the identified change under limited comparability.",
            "strength": strength,
            "evidence_links": comparison_links,
            "limitations": ["Causal strength is capped at SUPPORTED_WITH_LIMITATIONS under Rule v0."],
        })
    else:
        disposition = direct_claim["strength"] if direct_claim is not None else "INCONCLUSIVE"
        if not has_baseline:
            reason = ("Attribution to a triggering change remains unresolved without an eligible passing run."
                      if direct_claim is not None else "No eligible baseline selected; causal attribution abstained.")
        elif same_sha_present:
            reason = "Same-SHA passing job exists; intermittent/flaky behavior cannot be excluded."
        elif not mechanistic_link_confirmed:
            reason = "No confirmed direct mechanistic link between change and failing step."
        else:
            reason = "Multiple co-changes or unknown domains prevent causal separation."
        if reason not in limitations:
            limitations.append(reason)

    return {
        "verification_rule_version": VERIFICATION_RULE_VERSION,
        "disposition": disposition,
        "claims": claims,
        "confounds": confounds,
        "alternatives": alternatives,
        "limitations": limitations,
    }


def publish_diagnosis_revision(db_path: str | Path, repository_id: int, run_id: int,
                               attempt: int, *,
                               baseline_decision_id: str | None = None,
                               mechanistic_link_confirmed: bool = False,
                               evidence_mode: str = "explanation") -> dict[str, Any]:
    """Seal a new AnalysisSnapshot and publish a new Diagnosis revision."""
    with closing(_connect(db_path)) as conn, conn:
        return publish_revision(conn, repository_id, run_id, attempt,
                                baseline_decision_id=baseline_decision_id,
                                mechanistic_link_confirmed=mechanistic_link_confirmed,
                                evidence_mode=evidence_mode)


def publish_revision(conn: sqlite3.Connection, repository_id: int, run_id: int, attempt: int, *,
                     baseline_decision_id: str | None = None,
                     mechanistic_link_confirmed: bool = False,
                     evidence_mode: str = "explanation") -> dict[str, Any]:
    """Publish a revision inside the caller's transaction."""
    latest = conn.execute("""SELECT * FROM diagnosis
        WHERE repository_id=? AND github_run_id=? AND attempt_number=?
        ORDER BY revision DESC LIMIT 1""", (repository_id, run_id, attempt)).fetchone()
    if latest is None:
        raise InputError("Base diagnosis not found; ingest attempt first")
    base_report = json.loads(latest["report_json"])
    old_snapshot = conn.execute("SELECT manifest_json FROM analysis_snapshot WHERE id=?",
                                (latest["snapshot_id"],)).fetchone()
    manifest = json.loads(old_snapshot["manifest_json"])

    manifest["direct_failure_rule_version"] = RULE_VERSION
    manifest["verification_rule_version"] = VERIFICATION_RULE_VERSION
    baseline_decision = None
    domains = None
    comparison_links = []
    manifest.pop("baseline_decision_id", None)
    manifest.pop("comparison_evidence", None)
    base_report.pop("baseline_decision", None)
    if baseline_decision_id is not None:
        bd_row = conn.execute("""SELECT bd.* FROM baseline_decision bd JOIN job_execution job
            ON job.github_job_id=bd.failed_job_id AND job.repository_id=bd.repository_id
            WHERE bd.id=? AND bd.repository_id=? AND job.github_run_id=? AND job.attempt_number=?""",
            (baseline_decision_id, repository_id, run_id, attempt)).fetchone()
        if bd_row is None:
            raise InputError("BaselineDecision not found for repository")
        baseline_decision = json.loads(bd_row["decision_json"])
        comp_row = conn.execute("SELECT id, domains_json FROM comparison_result WHERE baseline_decision_id=?",
                                (baseline_decision_id,)).fetchone()
        domains = json.loads(comp_row["domains_json"]) if comp_row else {}
        manifest["baseline_decision_id"] = baseline_decision_id
        if comp_row:
            links = [json.loads(row[0]) for row in conn.execute(
                "SELECT link_json FROM comparison_citation WHERE comparison_id=? ORDER BY side",
                (comp_row["id"],))]
            if len(links) == 2 and all(conn.execute(
                """SELECT 1 FROM evidence_version WHERE id=? AND content_hash=?
                   AND availability='AVAILABLE'""",
                (link["evidence_version_id"], link["content_hash"])).fetchone() for link in links):
                comparison_links = links
                manifest["comparison_evidence"] = [link["evidence_version_id"] for link in links]
        if baseline_decision.get("selected_job_id") is not None and not comparison_links:
            base_report["limitations"].append("The passing-run comparison has no available input citations.")

    direct = _failure_claims(conn, repository_id, run_id, attempt, evidence_mode=evidence_mode)
    direct_claim = next((claim for claim in direct if claim["scope"] == "FAILED_STEP"), None)
    _record_diagnosis_evidence(manifest, direct)
    manifest["evidence_reasoning"] = f"{REASONING_VERSION}:{evidence_mode}"
    verified = verify_claims(base_report, baseline_decision=baseline_decision, direct_claim=direct_claim,
                             domains=domains, comparison_links=comparison_links,
                             mechanistic_link_confirmed=mechanistic_link_confirmed)
    new_rev = latest["revision"] + 1
    snapshot_hash = _digest(json.dumps(manifest, sort_keys=True, separators=(",", ":")))
    snapshot_id = str(uuid.uuid4())
    conn.execute("""INSERT OR IGNORE INTO analysis_snapshot VALUES (?,?,?,?,?,?)""",
                 (snapshot_id, repository_id, run_id, attempt, snapshot_hash,
                  json.dumps(manifest, sort_keys=True)))
    snap_row = conn.execute("""SELECT id FROM analysis_snapshot
        WHERE repository_id=? AND github_run_id=? AND attempt_number=? AND manifest_hash=?""",
        (repository_id, run_id, attempt, snapshot_hash)).fetchone()
    snapshot_id = snap_row["id"]

    new_diag_id = str(uuid.uuid4())
    new_report = {
        **base_report,
        "diagnosis_id": new_diag_id,
        "revision": new_rev,
        "analysis_snapshot_id": snapshot_id,
        "snapshot_hash": snapshot_hash,
        "disposition": verified["disposition"],
        "verification_rule_version": verified["verification_rule_version"],
        "claims": verified["claims"] + [claim for claim in direct if claim["scope"] == "JOB_FAILED_STEP"],
        "confounds": verified["confounds"],
        "alternatives": verified["alternatives"],
        "limitations": verified["limitations"],
    }
    if baseline_decision is not None:
        new_report["baseline_decision"] = baseline_decision

    for idx, claim in enumerate(new_report["claims"]):
        _store_claim(conn, snapshot_id, idx, claim)

    conn.execute("""INSERT INTO diagnosis VALUES (?,?,?,?,?,?,?,?)""",
                 (new_diag_id, repository_id, run_id, attempt, new_rev,
                  snapshot_id, snapshot_hash, json.dumps(new_report, sort_keys=True)))
    record_audit_event(conn, repository_id, "DIAGNOSIS_REVISION_PUBLISHED", "verifier",
                       new_diag_id, {"revision": new_rev, "snapshot_id": snapshot_id,
                                     "disposition": verified["disposition"]})
    return new_report
