"""Failure-mechanism claims derived from stored, redacted evidence."""

from __future__ import annotations

import json
import sqlite3
import uuid
from typing import Any

from .errors import InputError
from .direct_diagnosis import (Mechanism, RULE_VERSION, explains_failed_step, find_direct_mechanism,
                               summarized_failed_jobs)
from .failure_reasoning import MODES, attribute_failed_step, explain_step
from .step_evidence import link_timed_diagnostic
from .tool_errors import find_tool_errors

MAX_FAILED_JOBS = 64


def _record_diagnosis_evidence(manifest: dict, claims: list[dict]) -> None:
    manifest.pop("diagnosis_evidence", None)
    typed = sorted({link["evidence_version_id"] for claim in claims for link in claim["evidence_links"]
                    if link.get("source_kind") == "STEP_TIMELINE"})
    if typed:
        manifest["diagnosis_evidence"] = typed


def _timeline(conn: sqlite3.Connection, job) -> tuple[sqlite3.Row | None, list[dict]]:
    timeline = conn.execute("""SELECT id,content_hash,canonical_redacted_text,lineage_root
       FROM evidence_version WHERE job_id=? AND source_kind='STEP_TIMELINE' AND availability='AVAILABLE'""",
                            (job["execution_id"],)).fetchone()
    return timeline, [json.loads(line) for line in timeline["canonical_redacted_text"].splitlines()] if timeline else []


def _timed_mechanism(conn: sqlite3.Connection, job, log: str, evidence_mode: str, timeline,
                     steps: list[dict]) -> tuple[Mechanism | None, dict | None]:
    if not timeline:
        return None, None
    step = attribute_failed_step(log, steps)
    structured = evidence_mode == "explanation"
    finding = link_timed_diagnostic(log, steps) if not (step and step.anchors) else None
    explanation = (explain_step(step, structured=structured)
                   if not finding and step and (step.anchors or structured) else None)
    if explanation is not None:
        line = step.metadata_line
        detail = (f"expected {explanation.expected}, observed {explanation.observed}."
                  if explanation.expected else explanation.observed)
        mechanism = Mechanism("structured-failed-step" if structured else "ordered-step-diagnostic",
                              f"Step {step.name} failed: {detail}",
                              tuple((number, number) for number in
                                    sorted(set((*step.anchors, *explanation.lines)))))
    else:
        if finding is None:
            return None, None
        line = finding.step_line
        mechanism = Mechanism("timed-step-diagnostic", f"Step {finding.step_name} failed: {finding.detail}",
                              ((finding.log_line, finding.log_line),))
    span_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"traceroot:{timeline['id']}:{line}:{line}"))
    conn.execute("INSERT OR IGNORE INTO evidence_span VALUES (?,?,?,?,?)",
                 (span_id, timeline["id"], line, line, timeline["content_hash"]))
    link = {"evidence_version_id": timeline["id"], "content_hash": timeline["content_hash"],
            "span_id": span_id, "job_id": job["github_job_id"], "source_kind": "STEP_TIMELINE",
            "span": {"line_start": line, "line_end": line}, "relationship": "SUPPORTS",
            "lineage_root": timeline["lineage_root"], "availability": "AVAILABLE"}
    return mechanism, link


def _failure_claims(conn: sqlite3.Connection, repository_id: int, run_id: int, attempt: int, *,
                    evidence_mode: str) -> list[dict[str, Any]]:
    if evidence_mode not in MODES:
        raise InputError("Unknown evidence reasoning mode")
    jobs = conn.execute("""SELECT job.github_job_id, job.name, job.id AS execution_id, e.id, e.content_hash,
                                  e.canonical_redacted_text, e.availability, e.lineage_root
        FROM job_execution AS job LEFT JOIN evidence_version AS e
            ON e.job_id=job.id AND e.source_kind IN ('GITHUB_JOB_LOG', 'LOCAL_FIXTURE')
        WHERE job.repository_id=? AND job.github_run_id=? AND job.attempt_number=?
          AND job.conclusion IN ('failure', 'timed_out')
        ORDER BY job.github_job_id LIMIT ?""", (repository_id, run_id, attempt, MAX_FAILED_JOBS + 1)).fetchall()
    if not jobs or len(jobs) > MAX_FAILED_JOBS or len({job["github_job_id"] for job in jobs}) != len(jobs):
        return []
    diagnoses, relays = [], []
    missing = False
    for job in jobs:
        if job["availability"] != "AVAILABLE":
            missing = True
            continue
        log = job["canonical_redacted_text"]
        timeline, steps = _timeline(conn, job)
        mechanism = find_direct_mechanism(log)
        if mechanism is not None and not explains_failed_step(log, steps, mechanism):
            mechanism = None
        if mechanism is None:
            general = [item for item in find_tool_errors(log) if explains_failed_step(log, steps, item)]
            mechanism = general[0] if len(general) == 1 else None
        timing = None
        if mechanism is None:
            mechanism, timing = _timed_mechanism(conn, job, log, evidence_mode, timeline, steps)
        if mechanism is not None:
            diagnoses.append((job, mechanism, timing))
            continue
        required = summarized_failed_jobs(log)
        if required:
            relays.append(required)
        else:
            missing = True

    if not diagnoses:
        return []
    names = {job["name"].casefold() for job, _, _ in diagnoses}
    unresolved_relays = any(not any(name == required or name.startswith(required + " (") for name in names)
                            for relay in relays for required in relay)
    agreement = len({(cause.rule, cause.text) for _, cause, _ in diagnoses}) == 1
    if agreement and not missing and not unresolved_relays:
        return [_failure_claim(conn, diagnoses, scope="FAILED_STEP")]
    if evidence_mode == "explanation":
        causes: dict[tuple[str, str], list] = {}
        for item in diagnoses:
            causes.setdefault((item[1].rule, item[1].text), []).append(item)
        return [_failure_claim(conn, items, scope="JOB_FAILED_STEP") for items in causes.values()]
    return []


def _failure_claim(conn: sqlite3.Connection, diagnoses: list, *, scope: str) -> dict[str, Any]:
    links = []
    for job, mechanism, timing in diagnoses:
        if timing is not None:
            links.append(timing)
        evidence_id, content_hash = job["id"], job["content_hash"]
        for start, end in mechanism.spans:
            span_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"traceroot:{evidence_id}:{start}:{end}"))
            conn.execute("INSERT OR IGNORE INTO evidence_span VALUES (?,?,?,?,?)",
                         (span_id, evidence_id, start, end, content_hash))
            links.append({
                "evidence_version_id": evidence_id, "content_hash": content_hash,
                "span_id": span_id, "job_id": job["github_job_id"],
                "span": {"line_start": start, "line_end": end}, "relationship": "SUPPORTS",
                "lineage_root": job["lineage_root"], "availability": "AVAILABLE",
            })
    _, mechanism, _ = diagnoses[0]
    return {
        "claim_id": str(uuid.uuid4()), "claim_type": "CAUSAL", "scope": scope,
        "rule_id": mechanism.rule, "rule_version": RULE_VERSION,
        "text": mechanism.text, "strength": "SUPPORTED_WITH_LIMITATIONS", "evidence_links": links,
        "limitations": ["The cited log establishes the immediate failure mechanism. "
                        "A triggering change or underlying systemic cause requires additional evidence."],
    }


def _store_claim(conn: sqlite3.Connection, snapshot_id: str, index: int, claim: dict[str, Any]) -> None:
    conn.execute("INSERT INTO claim VALUES (?,?,?,?,?,?,?,?)",
                 (claim["claim_id"], snapshot_id, index, claim["claim_type"],
                  claim["text"], claim["strength"], json.dumps(claim["evidence_links"], sort_keys=True),
                  json.dumps(claim["limitations"], sort_keys=True)))
