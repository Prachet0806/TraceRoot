"""Collect, label, and freeze public GitHub Actions benchmark snapshots."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing, nullcontext
from pathlib import Path
from typing import Any, Callable

from .core import InputError, REDACTION_VERSION, redact_structure
from .github import GitHubClient, GitHubError, InstallationRevokedError, RateLimitError
from .log_parser import FAILED_CONCLUSIONS

SCHEMA_VERSION = 1
SPLITS = ("development", "held_out")
CATEGORIES = ("code_regression", "flaky_test", "infrastructure_network",
              "configuration", "other", "unresolved")
GROUND_TRUTH = ("confirmed_fix", "repeated_outcome", "expert_adjudicated", "unresolved")
MAX_CASES = 300
MAX_HISTORY = 5
SLUG = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path: Path, value: Any) -> None:
    """Publish a complete file with no overwrite, even with competing writers."""
    handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=path.parent, delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            json.dump(value, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def digest(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _positive(value: Any) -> bool:
    return type(value) is int and value > 0


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _records(value: Any, description: str) -> list[dict]:
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise InputError(f"{description} must be a list of objects")
    return value


def _repository(value: Any) -> tuple[str, str]:
    if not isinstance(value, str) or not SLUG.fullmatch(value):
        raise InputError("Use an owner/repo GitHub repository slug")
    owner, repo = value.split("/")
    if repo in (".", ".."):
        raise InputError("Invalid repository name")
    return owner, repo


def _selector(sample: dict) -> tuple[int, int]:
    run, attempt = sample.get("run_id"), sample.get("attempt")
    if not _positive(run) or not _positive(attempt):
        raise InputError("Run selectors require a positive run_id and attempt")
    return run, attempt


def discover(client: GitHubClient, repositories: list[str], *, per_repo: int,
             pages: int, created_after: str | None = None) -> dict:
    """Select recent failures and nearby successful runs; review before collection.

    ``created_after`` (ISO-8601) keeps only failures that started at or after that time,
    so a held-out window can postdate the rule freeze.
    """
    if not repositories or len({repo.lower() for repo in repositories}) != len(repositories):
        raise InputError("Supply unique repositories")
    if not 1 <= per_repo <= MAX_CASES or not 1 <= pages <= 10 or len(repositories) * per_repo > MAX_CASES:
        raise InputError(f"Use 1–10 pages and request at most {MAX_CASES} total runs")
    samples = []
    summaries = []
    for slug in repositories:
        owner, repo = _repository(slug)
        client.require_public_repository(owner, repo)
        runs: dict[int, dict] = {}
        for page in range(1, pages + 1):
            batch = client.list_completed_runs(owner, repo, per_page=50, page=page)
            for run in batch:
                if _positive(run.get("id")) and _positive(run.get("run_attempt")):
                    runs.setdefault(run["id"], run)
            if len(batch) < 50:
                break
        failures = [r for r in runs.values() if r.get("conclusion") == "failure"
                    and (created_after is None or (r.get("run_started_at") or "") >= created_after)][:per_repo]
        for failed in failures:
            earlier_passes = [
                {"run_id": candidate["id"], "attempt": candidate["run_attempt"]}
                for candidate in runs.values()
                if candidate.get("conclusion") == "success"
                and candidate.get("event") == failed.get("event") == "push"
                and _positive(failed.get("workflow_id"))
                and candidate.get("workflow_id") == failed["workflow_id"]
                and _text(failed.get("head_branch"))
                and candidate.get("head_branch") == failed["head_branch"]
                and _text(candidate.get("updated_at"))
                and _text(failed.get("run_started_at"))
                and candidate["updated_at"] < failed["run_started_at"]
            ]
            samples.append({"repository": slug, "run_id": failed["id"],
                            "attempt": failed["run_attempt"], "candidates": earlier_passes[:MAX_HISTORY]})
        summaries.append({"repository": slug, "examined_runs": len(runs),
                          "selected_failures": len(failures), "requested": per_repo})
    return {"schema_version": SCHEMA_VERSION, "selection": "recent completed runs, latest visible attempt",
            "created_after": created_after, "repositories": summaries, "samples": samples}


class CachedCollectionClient:
    """Resume interrupted collection from a local cache of *redacted* attempt snapshots.

    Only successful responses are cached. Errors are retried on the next run, so a rate
    limit can be waited out and the same command repeated with the same cache directory.
    """

    def __init__(self, client: GitHubClient, cache_dir: Path) -> None:
        self._client = client
        self._dir = cache_dir
        cache_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, *parts: object) -> Path:
        name = "__".join(re.sub(r"[^A-Za-z0-9_.-]", "_", str(part)) for part in parts)
        return self._dir / f"{name}.json"

    def _cached(self, path: Path, fetch: Callable[[], Any]) -> Any:
        if path.exists():
            return read_json(path)
        value = redact_structure(fetch())
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")
        temporary.replace(path)
        return value

    def collect_attempt(self, owner: str, repo: str, run_id: int, attempt: int, **kwargs: Any) -> dict:
        return self._cached(self._path("attempt", owner.lower(), repo.lower(), run_id, attempt),
                            lambda: self._client.collect_attempt(owner, repo, run_id, attempt, **kwargs))

    def compare_commits(self, owner: str, repo: str, base: str, head: str) -> dict:
        return self._cached(self._path("compare", owner.lower(), repo.lower(), base, head),
                            lambda: self._client.compare_commits(owner, repo, base, head))

    def __getattr__(self, name: str) -> Any:
        return getattr(self._client, name)


def collect(client: GitHubClient, manifest: dict, *, checkout_db: Path | None = None) -> dict:
    """Use optional, time-bounded checkout attestations from the installed service."""
    try:
        conn = (sqlite3.connect(checkout_db.resolve().as_uri() + "?mode=ro", uri=True)
                if checkout_db is not None else None)
        with closing(conn) if conn is not None else nullcontext():
            return _collect(client, manifest, conn)
    except sqlite3.Error as exc:
        raise InputError("Could not read checkout attestations from the TraceRoot database") from exc


def _attest(attempt: dict, conn: sqlite3.Connection | None) -> None:
    cutoff = attempt.get("completed_at_epoch")
    if conn is None or not _positive(cutoff):
        return
    for job in attempt["jobs"]:
        if not _positive(job.get("check_run_id")):
            continue
        row = conn.execute("""SELECT job.checked_out_sha, MAX(sub.created_at)
            FROM job_execution AS job JOIN job_submission AS sub
                USING (repository_id, github_run_id, attempt_number, check_run_id)
            WHERE job.repository_id=? AND job.github_run_id=? AND job.attempt_number=?
              AND job.github_job_id=? AND job.check_run_id=?
              AND job.checkout_status='INSTRUMENTED_CHECKOUT'
              AND sub.payload_kind='CHECKOUT_ATTESTATION' AND sub.attribution='JOB_SUBMITTED'
            GROUP BY job.id""", (attempt["repository_id"], attempt["github_run_id"],
                                 attempt["attempt_number"], job["github_job_id"],
                                 job["check_run_id"])).fetchone()
        if row and row[1] <= cutoff and isinstance(row[0], str) and re.fullmatch(r"[a-fA-F0-9]{7,64}", row[0]):
            job.update(checked_out_sha=row[0], checkout_status="INSTRUMENTED_CHECKOUT")


def _collect(client: GitHubClient, manifest: dict, conn: sqlite3.Connection | None) -> dict:
    """Replay explicit selectors and retain redacted evidence and collection failures."""
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        raise InputError("Unsupported sampling manifest")
    samples = _records(manifest.get("samples"), "samples")
    if not 1 <= len(samples) <= MAX_CASES:
        raise InputError(f"Select between 1 and {MAX_CASES} failed runs")

    parsed = []
    seen = set()
    for sample in samples:
        owner, repo = _repository(sample.get("repository"))
        run_id, attempt = _selector(sample)
        candidates = [_selector(item) for item in _records(sample.get("candidates", []), "candidates")]
        if len(candidates) > MAX_HISTORY or len(set(candidates)) != len(candidates):
            raise InputError(f"Use at most {MAX_HISTORY} unique candidate attempts per failed run")
        if (run_id, attempt) in candidates:
            raise InputError("The failed attempt cannot be its own candidate")
        key = owner.lower(), repo.lower(), run_id, attempt
        if key in seen:
            raise InputError("Duplicate run attempt in sampling manifest")
        seen.add(key)
        parsed.append((owner, repo, run_id, attempt, candidates))

    cases, exclusions = [], []
    cached_candidates: dict[tuple[int, int, int], dict] = {}
    seen_identities = set()
    for owner, repo, run_id, attempt, candidates in parsed:
        source = {"repository": f"{owner}/{repo}", "run_id": run_id, "attempt": attempt}
        try:
            failing = client.collect_attempt(owner, repo, run_id, attempt, public_benchmark=True)
        except (RateLimitError, InstallationRevokedError):
            raise
        except GitHubError as exc:
            exclusions.append({**source, "reason": str(exc)})
            continue
        if not any(job["conclusion"] in FAILED_CONCLUSIONS for job in failing["jobs"]):
            exclusions.append({**source, "reason": "No failed jobs in the selected attempt"})
            continue
        repository_id = failing["repository_id"]
        case_id = f"{repository_id}:{run_id}:{attempt}"
        if case_id in seen_identities:
            raise InputError("Duplicate GitHub attempt identity across repository aliases")
        seen_identities.add(case_id)
        _attest(failing, conn)
        evidence = []
        candidate_exclusions = []
        ancestry_map: dict[str, dict] = {}
        failing_shas = {job["checked_out_sha"] for job in failing["jobs"]
                        if job.get("checkout_status") == "INSTRUMENTED_CHECKOUT"
                        and job["conclusion"] in FAILED_CONCLUSIONS}
        for candidate_run, candidate_attempt in candidates:
            candidate_source = {"run_id": candidate_run, "attempt": candidate_attempt}
            cache_key = repository_id, candidate_run, candidate_attempt
            try:
                candidate = cached_candidates.get(cache_key)
                if candidate is None:
                    candidate = client.collect_attempt(
                        owner, repo, candidate_run, candidate_attempt, public_benchmark=True)
                    _attest(candidate, conn)
                    candidate = redact_structure(candidate)
                    cached_candidates[cache_key] = candidate
            except (RateLimitError, InstallationRevokedError):
                raise
            except GitHubError as exc:
                candidate_exclusions.append({**candidate_source, "reason": str(exc)})
                continue
            if candidate["repository_id"] != repository_id or candidate["conclusion"] != "success":
                candidate_exclusions.append({**candidate_source, "reason": "Candidate success is unverified"})
                continue
            earlier, cutoff = candidate.get("completed_at_epoch"), failing.get("completed_at_epoch")
            if not _positive(earlier) or not _positive(cutoff) or earlier >= cutoff:
                candidate_exclusions.append({**candidate_source, "reason": "Not proven to precede failure"})
                continue
            evidence.append(candidate)
            for job in candidate["jobs"]:
                if job.get("checkout_status") != "INSTRUMENTED_CHECKOUT" or job["conclusion"] != "success":
                    continue
                base = job["checked_out_sha"]
                for head in sorted(failing_shas - {base}):
                    key = f"{base}->{head}"
                    if key not in ancestry_map:
                        ancestry_map[key] = client.compare_commits(owner, repo, base, head)
        cases.append({
            "case_id": case_id, "source": source, "failing_attempt": redact_structure(failing),
            "candidate_attempts": evidence, "candidate_exclusions": candidate_exclusions,
            "ancestry_map": ancestry_map,
        })
    return {"schema_version": SCHEMA_VERSION, "redaction_version": REDACTION_VERSION,
            "sampling_manifest_sha256": digest(manifest), "cases": cases, "exclusions": exclusions}


def _cases(snapshot: dict) -> dict[str, dict]:
    if not isinstance(snapshot, dict) or snapshot.get("schema_version") != SCHEMA_VERSION:
        raise InputError("Unsupported evidence snapshot")
    entries = _records(snapshot.get("cases"), "cases")
    cases = {}
    for entry in entries:
        case_id = entry.get("case_id")
        if not _text(case_id) or case_id in cases:
            raise InputError("Missing or repeated case ID")
        cases[case_id] = entry
    if not cases:
        raise InputError("No collectable failures in evidence snapshot")
    return cases


def label_template(snapshot: dict) -> dict:
    return {"schema_version": SCHEMA_VERSION, "snapshot_sha256": digest(snapshot), "labels": [
        {"case_id": case_id, "source": case["source"], "family_id": case_id,
         "split": None, "representative": True, "category": None, "ground_truth": None,
         "failed_job_id": None, "failed_step_number": None, "failed_test": None,
         "accepted_causes": [], "supporting_spans": [], "confounds": [],
         "missing_evidence": [], "baseline_eligible": None, "expected_baseline_job_id": None,
         "reviewers": [], "disputed": False, "adjudication": None}
        for case_id, case in _cases(snapshot).items()
    ]}


def valid_span(jobs: dict[int, list[str]], span: Any) -> bool:
    if not isinstance(span, dict):
        return False
    job, start, end = (span.get(key) for key in ("job_id", "line_start", "line_end"))
    return (_positive(job) and _positive(start) and _positive(end)
            and start <= end <= len(jobs.get(job, [])))


def log_lines(case: dict) -> dict[int, list[str]]:
    return {job["github_job_id"]: job["log"].splitlines()
            for job in case["failing_attempt"]["jobs"] if job["conclusion"] in FAILED_CONCLUSIONS}


def _validate_label(case: dict, label: dict) -> None:
    case_id = case["case_id"]
    jobs = log_lines(case)
    if (label.get("category") not in CATEGORIES or label.get("ground_truth") not in GROUND_TRUTH
            or type(label.get("failed_job_id")) is not int or label["failed_job_id"] not in jobs
            or type(label.get("baseline_eligible")) is not bool):
        raise InputError(f"Missing or invalid category, ground truth, failed job or eligibility for {case_id}")
    step_number = label.get("failed_step_number")
    if step_number is not None:
        job = next(item for item in case["failing_attempt"]["jobs"]
                   if item["github_job_id"] == label["failed_job_id"])
        if not _positive(step_number) or not any(step.get("number") == step_number for step in job.get("steps", [])):
            raise InputError(f"Unknown failed step for {case_id}")
    for key in ("accepted_causes", "confounds", "missing_evidence", "reviewers"):
        values = label.get(key)
        if not isinstance(values, list) or not all(_text(value) for value in values):
            raise InputError(f"{key} must be a list of non-empty strings for {case_id}")
    unresolved = label["ground_truth"] == "unresolved"
    if (unresolved != (label["category"] == "unresolved")
            or unresolved == bool(label["accepted_causes"])):
        raise InputError(f"Inconsistent unresolved status and accepted causes for {case_id}")
    spans = _records(label.get("supporting_spans"), "supporting_spans")
    if any(not valid_span(jobs, span) for span in spans):
        raise InputError(f"Unresolvable label span for {case_id}")
    if not label["reviewers"] or not _text(label.get("adjudication")):
        raise InputError(f"Reviewer and adjudication notes are required for {case_id}")
    disputed = label.get("disputed", False)
    reviewers = {reviewer.strip().casefold() for reviewer in label["reviewers"]}
    if type(disputed) is not bool or (disputed and len(reviewers) < 2):
        raise InputError(f"Disputed causes require two distinct reviewers for {case_id}")
    expected = label.get("expected_baseline_job_id")
    candidate_jobs = {job["github_job_id"] for attempt in case["candidate_attempts"]
                      for job in attempt["jobs"] if job["conclusion"] == "success"}
    if (expected is not None and (not _positive(expected) or expected not in candidate_jobs
                                 or not label["baseline_eligible"])):
        raise InputError(f"Invalid expected baseline job for {case_id}")
    if label["baseline_eligible"] and not candidate_jobs:
        raise InputError(f"Baseline eligibility requires captured passing evidence for {case_id}")


def freeze(snapshot: dict, labels: dict) -> dict:
    """Seal labels and evidence together; reruns remain in one family and split."""
    cases = _cases(snapshot)
    if (not isinstance(labels, dict) or labels.get("schema_version") != SCHEMA_VERSION
            or labels.get("snapshot_sha256") != digest(snapshot)):
        raise InputError("Labels must refer to the exact evidence snapshot")
    decisions = {}
    family_splits, repository_splits, run_families = {}, {}, {}
    representatives: dict[str, int] = {}
    for label in _records(labels.get("labels"), "labels"):
        case_id, family, split = (label.get(key) for key in ("case_id", "family_id", "split"))
        if (not _text(case_id) or case_id not in cases or case_id in decisions
                or not _text(family) or split not in SPLITS or type(label.get("representative")) is not bool):
            raise InputError("Each case needs one label with a family, split, and representative flag")
        case = cases[case_id]
        attempt = case["failing_attempt"]
        repo_id, run_id = attempt["repository_id"], attempt["github_run_id"]
        if (family_splits.setdefault(family, split) != split
                or repository_splits.setdefault(repo_id, split) != split
                or run_families.setdefault((repo_id, run_id), family) != family):
            raise InputError("Keep repositories, incident families and rerun attempts together")
        representatives[family] = representatives.get(family, 0) + int(label["representative"])
        _validate_label(case, label)
        decisions[case_id] = redact_structure(label)
    if set(cases) != set(decisions) or any(count != 1 for count in representatives.values()):
        raise InputError("Label every captured case and choose exactly one representative per family")
    payload = {"schema_version": SCHEMA_VERSION, "snapshot": snapshot, "labels": decisions}
    return {**payload, "corpus_sha256": digest(payload)}


def benchmark_inputs(corpus: dict, split: str) -> list[tuple[dict, dict]]:
    if not isinstance(corpus, dict) or corpus.get("schema_version") != SCHEMA_VERSION:
        raise InputError("Unsupported frozen corpus")
    payload = {key: value for key, value in corpus.items() if key != "corpus_sha256"}
    if corpus.get("corpus_sha256") != digest(payload):
        raise InputError("Frozen corpus checksum mismatch")
    cases = _cases(corpus["snapshot"])
    selected = [(cases[case_id], label) for case_id, label in corpus["labels"].items()
                if label["representative"] and label["split"] == split]
    if not selected:
        raise InputError(f"No representative families in the {split} split")
    return sorted(selected, key=lambda pair: pair[1]["family_id"])
