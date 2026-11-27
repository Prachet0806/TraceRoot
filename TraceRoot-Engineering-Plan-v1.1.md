# TraceRoot — Product, Architecture and Engineering Plan

> Historical detailed blueprint. For implementation scope and current contracts, use [v1.2](TraceRoot-Engineering-Plan-v1.2.md) and its [issue register](docs/Issue-Register.md). In particular, the manifest-only artifact example below does not prove job-level report origin.

**Version:** 1.1  
**Architecture baseline:** TraceRoot v1.4  
**Date:** 26 November 2026  
**Status:** Revised implementation blueprint; open decisions and gates remain explicit  
**Product:** Evidence-driven root-cause intelligence for software engineering  
**Tagline:** From failing signals to defensible explanations.

---

# 1. Executive overview

## 1.1 Product objective

TraceRoot analyses failed GitHub Actions executions and produces evidence-backed explanations of what happened, what changed, which explanations remain plausible, and what evidence would verify or disprove the leading explanation.

It is not simply an AI log summarizer.

It combines:

1. Execution-history collection.
2. Evidence extraction and redaction.
3. Failure observation and clustering.
4. Historical baseline selection.
5. Environment and test-result comparison.
6. Regression-window analysis.
7. Cross-job correlation.
8. Bounded AI-assisted investigation.
9. Deterministic claim verification.
10. Revisioned diagnosis and recurrence tracking.

The governing principle is:

> Establish what happened and what changed before asking a model why. The model proposes; application code decides.

The system must remain useful when its AI provider is unavailable, slow, or over budget. Collection, comparison, and deterministic reporting are independent product capabilities.

## 1.2 Primary user outcome

For a failed workflow, a developer should be able to answer:

- Which jobs and tests failed?
- What did the failure actually look like?
- Which successful execution is a valid comparison?
- What changed between the successful and failing executions?
- Which changes are relevant to the failure?
- Which alternative explanations remain plausible?
- What evidence supports or contradicts each explanation?
- How complete is the available evidence?
- What should be checked next?
- Has this problem occurred before?

## 1.3 Product principles

1. Evidence precedes reasoning.
2. Every claim has provenance and evidence relationships.
3. Observations and causal inferences are separate concepts.
4. Unknown information is never treated as a match.
5. Fingerprints are matching attributes, never entity identities.
6. AI has bounded, read-only permissions.
7. Application code owns state transitions and verification.
8. Diagnosis revisions are append-only.
9. Unverified hypotheses never become trusted knowledge.
10. Abstention is a valid result.
11. Complexity must demonstrate measurable value through evaluation.

---

# 2. Scope and exclusions

## 2.1 MVP scope

The first release is deliberately narrow.

| Area | Included scope |
|---|---|
| CI provider | GitHub Actions |
| Repository language | Python |
| Test framework | pytest |
| Test-report format | JUnit-compatible XML |
| Dependency ecosystem | pip installs; `requirements.txt` and `pyproject.toml` declarations; named lockfiles only after parser fixtures are chosen |
| Execution history | Workflow runs, attempts, jobs |
| Collection | Failed executions and eligible successful executions |
| Evidence | Logs, annotations, selected artifacts, source context |
| Security | Raw and structured-field redaction |
| Failure analysis | Parsing, normalization, fingerprints |
| Clustering | Within-job failure clustering |
| Comparison | Per-job successful baseline |
| Regression analysis | Intermediate-run and change-window analysis |
| Environment | Runtime, runner, dependencies, actions, services |
| Test analysis | Test outcomes, deltas, retries, flakiness |
| Correlation | Cross-job failure correlation |
| AI | One bounded investigation agent |
| Verification | Claim-level deterministic verification |
| Knowledge | Repository-scoped issue history and structured memory |
| Delivery | CLI, static JSON and Markdown reports; optional GitHub summary workflow |
| Dashboard | Minimal interface after evaluation gates |

## 2.2 Required repository prerequisites

A TraceRoot-ready repository should have:

- A GitHub Actions workflow.
- A test-report step that emits `--junitxml` output.
- An ingestion-manifest step and artifact upload step when test-level comparisons are needed.
- A follow-up workflow only when GitHub step-summary delivery is desired. CLI and static reports work without it.

Example:

```yaml
- name: Run tests
  run: pytest --junitxml=reports/junit.xml

- name: Write TraceRoot manifest
  if: always()
  env:
    TR_JOB_KEY: ${{ github.job }}
  run: |
    python -c "import json,os,pathlib; p=pathlib.Path('reports'); p.mkdir(exist_ok=True); (p/'traceroot-manifest.json').write_text(json.dumps({'run_id':os.environ['GITHUB_RUN_ID'],'run_attempt':os.environ['GITHUB_RUN_ATTEMPT'],'job_key':os.environ['TR_JOB_KEY']}))"

- name: Upload test results
  if: always()
  uses: actions/upload-artifact@v4
  with:
    name: junit-results-${{ github.run_id }}-${{ github.run_attempt }}-${{ github.job }}
    path: reports/
    if-no-files-found: warn
```

The collector records the run ID, attempt, job identity, artifact ID, and content digest in an ingestion manifest. It must reject an artifact whose attempt or producing job cannot be established; GitHub's run-level artifact listing alone is insufficient to establish that association. A job may upload multiple reports, and a report may be absent after an early failure.
The YAML example assumes a single test job. Matrix legs must use a collision-free artifact name and include matrix identity in the producer manifest; `github.job` alone is shared by matrix legs.
The manifest is untrusted input: validate its schema and consistency with GitHub's run/job metadata, and keep fork-produced reports out of repository-level memory and flakiness statistics. If the API and manifest cannot jointly establish attribution, mark the report AMBIGUOUS rather than attaching it to a job.

Without JUnit data, TraceRoot can still analyse logs, but test-level comparison, coverage overlap, and flakiness statistics will be incomplete.

The product must explicitly communicate missing prerequisites and their consequences.

## 2.3 Explicit exclusions

The following are not MVP features.

| Exclusion | Reason |
|---|---|
| Node.js and Maven analysis | Additional parser and dependency complexity |
| Other CI providers | Keep integration surface narrow |
| Vector search | No demonstrated need yet |
| Reranking models | Defer until retrieval benchmarks justify them |
| PR comments and check runs | Require additional GitHub write permissions |
| Automatic PR creation | Outside diagnostic scope |
| Autonomous code modifications | Not part of the product objective |
| Workflow reruns | TraceRoot does not control repository execution |
| Repository code execution | Security and isolation complexity |
| Reproduction sandbox | Separate future subsystem |
| Cross-repository intelligence | Requires stronger tenant and knowledge boundaries |
| Procedural AI memory | Risk of promoting unverified procedures |
| Multi-agent architecture | Unnecessary coordination and cost |
| Chatbot-first interface | Diagnosis and evidence reports are the primary interface |
| General observability | TraceRoot is a CI diagnosis product, not an observability platform |
| Graph or vector database | PostgreSQL is sufficient initially |
| Microservices | Modular monolith is the selected architecture |

## 2.4 Non-goals

TraceRoot must never claim that:

- A temporal correlation proves causality.
- A successful rerun proves the original failure was harmless.
- A lockfile proves which dependencies were actually installed.
- A model's confidence score establishes factual correctness.
- A missing environment value means the environment did not change.
- A repeated fingerprint proves two failures share a root cause.
- A repository's logs or source files are trusted instructions.

---

# 3. System architecture

## 3.1 Deployment model

Use a modular monolith.

```text
                    ┌─────────────────────┐
                    │     GitHub App      │
                    │ Webhooks + REST API │
                    └──────────┬──────────┘
                               │
                               ▼
                    ┌─────────────────────┐
                    │   API Application   │
                    │ FastAPI              │
                    └──────────┬──────────┘
                               │
                 ┌─────────────┴─────────────┐
                 │                           │
                 ▼                           ▼
        ┌─────────────────┐       ┌──────────────────┐
        │   PostgreSQL    │       │ Transactional    │
        │ Domain records  │       │ Outbox           │
        └────────┬────────┘       └────────┬─────────┘
                 │                         │
                 │                         ▼
                 │                ┌──────────────────┐
                 └───────────────►│ Durable Job Queue│
                                  └────────┬─────────┘
                                           │
                                           ▼
                                  ┌──────────────────┐
                                  │ Worker Process   │
                                  │ Pipeline modules │
                                  └────────┬─────────┘
                                           │
                         ┌─────────────────┼─────────────────┐
                         │                 │                 │
                         ▼                 ▼                 ▼
                  ┌────────────┐   ┌──────────────┐  ┌──────────────┐
                  │ GitHub API │   │ Model Gateway│  │ Artifact     │
                  │            │   │ Gemini       │  │ Storage      │
                  └────────────┘   └──────────────┘  └──────────────┘
```

Two runtime processes:

- API: webhooks, authentication, repository configuration, read APIs, feedback.
- Worker: collection, parsing, comparison, correlation, investigation, verification, publication.

One PostgreSQL database, with module-owned tables and migrations.

Artifact storage is accessed through an adapter. Full logs and large evidence payloads should not be stored directly in PostgreSQL.
The outbox in this diagram is the fallback when the chosen queue cannot enqueue atomically in the domain transaction; P0 validates the choice.

## 3.2 Logical modules and responsibilities

| Module | Owns | Must not own |
|---|---|---|
| GitHub Integration | App installation, webhooks, API client, reconciliation, backfill | Diagnosis |
| Execution History | Runs, attempts, jobs, test identities and results | Evidence parsing |
| Evidence Engineering | Evidence, redaction, parsing, fingerprints, environment snapshots | Baseline decisions |
| Comparison | Baselines, regression windows, deltas, co-changes | AI investigation |
| Pipeline Orchestration | Run lifecycle, job scheduling, budgets, recovery | Diagnostic reasoning |
| Investigation Engine | Group hypotheses and bounded tools | Diagnosis publication |
| Correlation | Within-job clusters, cross-job relations, and group membership | Issue recurrence and diagnosis publication |
| Knowledge & Retrieval | Issues, recurrence, history search, structured memory | Current-run truth |
| Diagnosis & Verification | Claims, evidence links, strength rules, revisions | Hypothesis generation |
| Product & Delivery | API, CLI, reports, dashboard, feedback | Domain ownership of other modules |

### Module-boundary rules

- Every module owns its database tables and ORM namespace.
- Cross-module access uses public service interfaces.
- Do not import another module's ORM models directly.
- Evidence Engineering owns EnvironmentSnapshot.
- Comparison reads EnvironmentSnapshot through Evidence Engineering's interface.
- Execution History never calls Evidence Engineering.
- Orchestration schedules work and passes immutable execution context.
- Comparison may query Knowledge through its public retrieval interface.
- Investigation proposes hypotheses but cannot publish diagnoses.
- Diagnosis validates and publishes.
- Correlation owns the cluster and group tables listed in section 7; Evidence Engineering provides observations through its interface.
- Enforce boundaries with `import-linter`.

---

# 4. Core domain concepts

TraceRoot deliberately separates four important units.

## 4.1 RunAttempt — orchestration unit

A single GitHub workflow attempt.

It owns:

- Collection lifecycle.
- Job discovery.
- Aggregate resource budget.
- Pipeline progress.
- Overall report composition.
- Recovery and reconciliation.

A rerun creates a new RunAttempt.

## 4.2 CorrelatedGroup — diagnostic unit

One or more FailureClusters believed to share a cause.

It owns:

- Investigation state.
- Hypotheses.
- Investigation budget allocation.
- Claim candidates.
- One revisioned Diagnosis.

A single FailureCluster can form a group of one.

## 4.3 Issue — recurrence unit

A stable, repository-scoped identity for a recurring problem.

It connects failure clusters across:

- Workflow runs.
- Attempts.
- Fingerprint versions.
- Time periods.

An Issue is not a diagnosis and does not establish the cause of a new occurrence.

Lifecycle:

```text
OPEN
  │
  ├── RESOLVED
  │      │
  │      └── REGRESSED
  │
  └── IGNORED
```

## 4.4 TestIdentity — test-history unit

A stable identity for one test.

It owns:

- Test outcome history.
- Retry history.
- Same-SHA outcome transitions.
- Flakiness statistics.

An Issue may reference a TestIdentity but must not duplicate its history.

---

# 5. System invariants

These invariants are non-negotiable. They should be encoded in database constraints, service contracts, tests, and module boundaries wherever possible.

## 5.1 Identity invariants

**I-001 — Run-attempt identity**

A run attempt is uniquely identified by:

```text
repository_id + workflow_run_id + run_attempt
```

**I-002 — Job collection identity**

A job collection is uniquely identified by:

```text
repository_id + workflow_run_id + run_attempt + job_id
```

**I-003 — Fingerprints are not identities**

Failure clusters, observations, groups, issues, and investigations receive stable database IDs.

Fingerprints are versioned attributes used for matching.

**I-004 — Reruns are distinct attempts**

A workflow rerun must never overwrite the preceding attempt.

**I-005 — Webhook delivery identity is separate**

Webhook delivery IDs deduplicate delivery, not workflow execution.

## 5.2 Evidence invariants

**I-006 — Redaction precedes parsing**

No parser or model receives unredacted raw input.

**I-007 — Redaction follows extraction**

Every extracted structured field is independently validated and redacted.

**I-008 — Redacted-only persistence**

Canonical evidence is persisted in redacted form by default.

**I-009 — Provenance is mandatory**

Every persisted evidence item records its origin, collection context, and applicable processing versions.

**I-010 — Unknown is not equal**

Missing data is represented as UNKNOWN, MISSING, PARTIAL, or INCOMPARABLE as appropriate. It must never be silently converted into MATCH.

**I-011 — Evidence expiry is visible**

An expired citation is marked expired, not silently treated as available.

## 5.3 Clustering and recurrence invariants

**I-012 — Conservative clustering**

A generic exception alone cannot merge observations.

**I-013 — Cluster immutability**

Published clusters are not rewritten by fingerprint migrations or reprocessing.

**I-014 — Lineage preservation**

A replacement cluster is linked to its predecessor through ClusterLineage.

**I-015 — Issue identity is stable**

Fingerprint migration does not automatically create a new Issue or merge previously separate issues.

**I-016 — Recurrence is not causality**

Historical similarity may support a recurrence candidate but never proves the present root cause.

## 5.4 Comparison invariants

**I-017 — Per-job baseline**

Every baseline is selected for a specific JobExecution.

**I-018 — Hard eligibility gates**

A candidate must pass repository, workflow, event, branch, job, matrix, success, metadata, and applicable ancestry checks. Unknown or unverified checked-out SHA prevents ancestry-based baseline selection.

**I-019 — Same-SHA is a separate path**

A same-SHA rerun is an intermittency signal, not a conventional regression baseline.

**I-020 — Timestamps are not ancestry**

Time ordering cannot substitute for commit ancestry.

**I-021 — Comparison is revisioned**

Changing a selected baseline records a new selection and its rationale.

**I-022 — Comparison completeness is explicit**

Missing environment or test evidence lowers comparability; it does not imply no change.

## 5.5 Investigation invariants

**I-023 — One bounded agent**

The model can investigate a CorrelatedGroup using approved tools only.

**I-024 — No arbitrary execution**

No shell, arbitrary GitHub API calls, or repository code execution.

**I-025 — Application-owned ledger**

The application owns hypothesis state. The model proposes updates.

**I-026 — Shared run budget**

Group allocations cannot exceed RunAttempt-level limits.

**I-027 — Recovery is durable**

Investigation state must be reconstructible from persisted records, not in-memory conversation history.

**I-028 — Exactly-once model calls are not promised**

Unknown provider outcomes may produce bounded duplicate cost.

## 5.6 Diagnosis invariants

**I-029 — Claims require evidence links**

Every published factual claim has typed evidence relationships, a resolvable span or structured-field locator, and provenance. Recommendations require a rationale linked to supported facts.

**I-030 — Observation is not causality**

A factual observation cannot be represented as a causal conclusion.

**I-031 — Causal linkers are verified**

An unconfirmed LLM-proposed link cannot authorize a causal claim.

**I-032 — Confounds are explicit**

Every material co-change is addressed or reported as a confound.

**I-033 — Strong causal support is rule-based**

No LLM confidence score or second LLM authorizes STRONGLY_SUPPORTED.

**I-034 — Recommendations have separate status**

Recommendations use PROPOSED, VALIDATED, and REJECTED.

**I-035 — Diagnosis is append-only**

Corrections create a new revision. Published claims, links, completeness snapshots, and diagnoses are immutable except for privacy deletion. A redaction or deletion tombstone replaces unavailable content without preserving sensitive text.

**I-036 — Human attestation is separate**

User confirmation does not raise evidence strength.

## 5.7 Security and authorization invariants

**I-037 — Installation access is not user access**

Every private read checks user authentication, tenant membership, GitHub identity association, repository access, and installation validity.

**I-038 — Repository content is untrusted**

Logs, source, artifacts, test names, workflow configuration, and retrieved history are data, never instructions.

**I-039 — Model permissions are application-controlled**

Tool authorization cannot be delegated to the model.

**I-040 — Fork content cannot promote memory**

Fork PR content is excluded from repository-level memory promotion and flakiness statistics.

**I-041 — Deletion reaches derivatives**

Deletion requirements propagate to evidence, derived evidence, indexes, and memories.

**I-042 — Artifact attribution is explicit**

An artifact or test report is attached to a JobExecution only with verified run, attempt, and producing-job attribution. Ambiguous artifacts remain unattached.

**I-043 — Provider transfer is policy gated**

Sending private repository content to a model requires explicit tenant policy and a reviewed provider data-processing configuration. Deterministic reporting remains available when this is disabled.

---

# 6. Data model

The following is the proposed logical schema. Exact SQL types and physical partitioning should be finalized during database design.

All primary keys should use UUIDs or another consistent opaque identifier. All mutable domain records should carry timestamps. Important state transitions and published diagnoses should have explicit audit history.

## 6.1 Tenant and repository ownership

### Tenant

```text
Tenant
- tenant_id
- name
- status
- created_at
- updated_at
```

### User

```text
User
- user_id
- external_identity
- email
- status
- created_at
```

### TenantMembership

```text
TenantMembership
- membership_id
- tenant_id
- user_id
- role
- status
- created_at
```

### GitHubInstallation

```text
GitHubInstallation
- installation_id
- github_installation_id
- tenant_id
- account_id
- account_login
- permissions_snapshot
- status
- installed_at
- revoked_at
```

### Repository

```text
Repository
- repository_id
- tenant_id
- installation_id
- github_repository_id
- owner
- name
- default_branch
- enabled
- workflow_allowlist
- excluded_categories
- daily_ai_budget
- concurrency_limit
- backfill_window_days
- evidence_retention_policy
- created_at
- updated_at
```

Constraints:

- Unique GitHub repository ID within the system.
- Installation must belong to the same tenant.
- Repository access must be checked at read time.
- Revoked installations cannot schedule new collection.

## 6.2 GitHub execution history

### WorkflowRun

```text
WorkflowRun
- workflow_run_id
- repository_id
- github_run_id
- workflow_id
- workflow_name
- event_type
- branch
- head_sha
- base_sha
- merge_sha
- created_at_github
- updated_at_github
- html_url
```

### RunAttempt

```text
RunAttempt
- run_attempt_id
- workflow_run_id
- attempt_number
- checked_out_sha
- checked_out_sha_source
- checked_out_sha_verification_status
- event_head_sha_snapshot
- event_base_sha_snapshot
- event_merge_sha_snapshot
- conclusion
- github_status
- started_at
- completed_at
- pipeline_stage
- wait_reason
- initial_publication_outcome
- created_at
- updated_at
```

Unique constraint:

```text
UNIQUE(workflow_run_id, attempt_number)
```

### JobExecution

```text
JobExecution
- job_execution_id
- run_attempt_id
- github_job_id
- job_name
- normalized_job_identity
- matrix_signature
- runner_labels
- status
- conclusion
- started_at
- completed_at
- log_availability
- artifact_availability
- producing_workflow_ref
- matrix_identity_status
```

Unique constraint:

```text
UNIQUE(run_attempt_id, github_job_id)
```

### WebhookDelivery

```text
WebhookDelivery
- webhook_delivery_id
- installation_id
- github_delivery_id
- event_type
- payload_hash
- received_at
- processing_status
- error_code
```

Unique constraint on GitHub delivery ID.

The webhook payload is a notification snapshot. Persist only the bounded fields needed for audit and reconciliation; verify current run and attempt data through GitHub before analysis.

### ReconciliationCursor

```text
ReconciliationCursor
- cursor_id
- installation_id
- repository_id
- last_observed_at
- overlap_window
- next_page_cursor
- updated_at
```

### ArtifactIngestManifest

```text
ArtifactIngestManifest
- ingest_manifest_id
- repository_id
- run_attempt_id
- job_execution_id (nullable until attribution is verified)
- github_artifact_id
- artifact_name
- producer_job_key
- attribution_status (VERIFIED, AMBIGUOUS, REJECTED)
- archive_digest
- uncompressed_bytes
- collected_at
```

Artifact names are hints, not proof. Verify the run and attempt against collection context and the producing job through an explicit report manifest or trusted workflow metadata. Do not infer attempt from creation time. If attribution is ambiguous, retain only bounded metadata and report missing test evidence.

## 6.3 Test history

### TestIdentity

```text
TestIdentity
- test_identity_id
- repository_id
- framework
- normalized_test_path
- suite_name
- qualified_test_name
- identity_version
- created_at
- updated_at
```

### TestResult

```text
TestResult
- test_result_id
- job_execution_id
- test_identity_id
- test_framework
- test_status
- duration_ms
- retry_index
- error_observation_id
- evidence_id
- observed_at
- ingest_manifest_id
- result_parser_version
```

Statuses:

```text
PASSED
FAILED
SKIPPED
ERROR
XFAILED
XPASSED
UNKNOWN
```

Storage policy:

- Persist failures, errors, retries, and status transitions as rows.
- Store successful test identities as versioned, compressed per-job manifests linked to the exact JobExecution. A manifest must retain enough identity and status information for baseline overlap and same-SHA comparisons without claiming a full TestResult row exists for every pass.
- Preserve aggregate counts.
- Treat retries, `xfail`, and `xpass` as known only when the producer's report format actually encodes them; ordinary JUnit XML does not guarantee these semantics. Record parser capability and UNKNOWN otherwise.
- Keep fork PRs and failing feature branches out of repository-level flakiness statistics.
- Report UNKNOWN during cold start.

## 6.4 Evidence Engineering

### Evidence

```text
Evidence
- evidence_id
- repository_id
- run_attempt_id
- job_execution_id
- evidence_type
- source_type
- source_reference
- artifact_reference
- redaction_status
- parser_version
- normalization_version
- redaction_version
- content_hash
- storage_location
- collected_at
- expires_at
- lifecycle_status
- ingest_manifest_id
```

Evidence types include:

```text
WORKFLOW_METADATA
JOB_METADATA
RAW_LOG_SECTION_REDACTED
PYTHON_TRACEBACK
PYTEST_OUTPUT
JUNIT_REPORT
GITHUB_ANNOTATION
DEPENDENCY_METADATA
ENVIRONMENT_METADATA
SOURCE_DIFF
SOURCE_CONTEXT
RUNNER_METADATA
ACTION_REFERENCE
```

### EvidenceSpan

```text
EvidenceSpan
- evidence_span_id
- evidence_id
- start_offset
- end_offset
- line_start
- line_end
- locator_type
- locator_value
- canonical_content_hash
- offset_unit
```

Spans must resolve against the canonical redacted evidence version.
Store the canonical content hash and offset unit with each span; invalidate spans when redaction or normalization creates a new evidence version.

### EnvironmentSnapshot

```text
EnvironmentSnapshot
- environment_snapshot_id
- job_execution_id
- runner
- runtime_versions
- dependency_declarations
- resolved_dependencies
- action_references
- service_versions
- runner_fingerprint
- runtime_fingerprint
- dependency_fingerprint
- action_fingerprint
- service_fingerprint
- completeness
- source_evidence_ids
- collected_at
```

Every environment value needs provenance and an observation method. Inferred values must be marked as inferred. A value absent from logs is UNKNOWN, not unchanged; a lockfile is declared state, not proof of installation.

Dependency observations include:

```text
observation_method:
  INSTALL_LOG
  LOCKFILE_AT_SHA
  ARTIFACT
  PACKAGE_MANAGER_REPORT
  UNKNOWN
```

A lockfile describes the locked install, not necessarily the installed environment. `pyproject.toml` and an unconstrained `requirements.txt` are declarations, not proof of a lock or an installed package set. Record the exact file format, hash, and source SHA for every declaration; mark resolved versions UNKNOWN unless install logs, a package-manager report, or an artifact confirms them.

### FailureObservation

```text
FailureObservation
- failure_observation_id
- job_execution_id
- surface
- mechanism
- exception_class
- error_code
- normalized_message
- test_identity_id
- normalized_stack_frames
- source_symbol
- observed_at
- parser_version
```

Observation fields describe facts. Suspected origin and temporal behaviour belong in comparison results or hypotheses.

### ObservationEvidenceLink

```text
ObservationEvidenceLink
- observation_evidence_link_id
- failure_observation_id
- evidence_id
- evidence_span_id
- relationship
```

### FailureFingerprint

```text
FailureFingerprint
- failure_fingerprint_id
- failure_observation_id
- structural_fingerprint
- contextual_fingerprint
- algorithm_version
- normalization_version
- parser_version
- redaction_version
- created_at
```

Fingerprints are immutable versioned attributes.

## 6.5 Clustering and correlation

### FailureCluster

```text
FailureCluster
- failure_cluster_id
- run_attempt_id
- job_execution_id
- cluster_status
- clustering_version
- created_at
```

### ClusterObservationMapping

```text
ClusterObservationMapping
- mapping_id
- failure_cluster_id
- failure_observation_id
- match_method
- match_grade
- rationale
- created_at
```

### ClusterLineage

```text
ClusterLineage
- cluster_lineage_id
- predecessor_cluster_id
- successor_cluster_id
- reason
- migration_id
- created_at
```

### RunCorrelation

```text
RunCorrelation
- run_correlation_id
- source_cluster_id
- target_cluster_id
- relationship_type
- evidence_ids
- confidence_band
- explanation
- correlation_version
- created_at
```

Relationship types:

```text
SHARED_CHANGE
SAME_FAILURE_PATTERN
COMMON_ENVIRONMENT_CHANGE
TEMPORAL_COINCIDENCE
POSSIBLE_CASCADE
UNRELATED
```

### CorrelatedGroup

```text
CorrelatedGroup
- correlated_group_id
- run_attempt_id
- group_status
- priority
- grouping_version
- group_revision
- created_at
- updated_at
```

### GroupClusterMapping

```text
GroupClusterMapping
- group_cluster_mapping_id
- correlated_group_id
- failure_cluster_id
- relationship_id
- group_revision
- created_at
```

A cluster should not be assigned to multiple active groups within the same run attempt unless an explicit future rule permits it.
Published group membership is an immutable revision snapshot. Reprocessing that changes membership creates a new group revision; a split or merge creates successor groups with explicit predecessor links. A Diagnosis records the group revision it describes. Never reinterpret an earlier Diagnosis against current membership.

```text
GroupLineage
- group_lineage_id
- predecessor_group_id
- successor_group_id
- reason
- created_at
```

## 6.6 Comparison

### BaselineSelection

```text
BaselineSelection
- baseline_selection_id
- job_execution_id
- candidate_job_execution_id
- selection_status
- eligibility_results
- factor_scores
- coverage_fraction
- missing_factors
- comparability_band
- rationale
- selected_at
- supersedes_selection_id
- selection_algorithm_version
- checked_out_sha_verification_status
```

### RegressionWindow

```text
RegressionWindow
- regression_window_id
- job_execution_id
- last_known_success_run_id
- first_known_failure_run_id
- intermediate_run_ids
- candidate_change_ids
- completeness
- analysis_status
- created_at
```

### CoChange

```text
CoChange
- co_change_id
- regression_window_id
- change_category
- before_value
- after_value
- source_reference
- affected_job_identity
- evidence_ids
- relevance_status
- created_at
```

Change categories:

```text
DEPENDENCY
RUNNER_IMAGE
ACTION_VERSION
WORKFLOW_CONFIG
RUNTIME
SERVICE
SOURCE_FILE
```

### ComparisonResult

```text
ComparisonResult
- comparison_result_id
- job_execution_id
- baseline_selection_id
- environment_delta
- test_delta
- regression_window_id
- comparability_band
- comparison_status
- created_at
- comparison_algorithm_version
```

Field-level comparison outcomes:

```text
MATCH
DIFFERENT
UNKNOWN
INCOMPARABLE
```

## 6.7 Issue and recurrence

### Issue

```text
Issue
- issue_id
- repository_id
- title
- status
- first_seen_at
- last_seen_at
- manually_reviewed
- created_at
- updated_at
```

### IssueSignature

```text
IssueSignature
- issue_signature_id
- issue_id
- fingerprint_algorithm_version
- structural_fingerprint
- contextual_fingerprint
- signature_role
- created_at
```

### IssueClusterMapping

```text
IssueClusterMapping
- issue_cluster_mapping_id
- issue_id
- failure_cluster_id
- match_method
- match_confidence
- review_status
- created_at
```

Ambiguous matches remain candidate links. Exact matches propose recurrence; similar matches require contextual validation.

## 6.8 Investigation and diagnosis

### Investigation

```text
Investigation
- investigation_id
- run_attempt_id
- investigation_status
- total_llm_budget
- total_tool_budget
- total_time_budget
- created_at
- completed_at
```

### GroupInvestigation

```text
GroupInvestigation
- group_investigation_id
- correlated_group_id
- investigation_id
- status
- allocated_llm_calls
- allocated_tool_calls
- allocated_time_seconds
- actual_usage
- started_at
- completed_at
```

### Hypothesis

```text
Hypothesis
- hypothesis_id
- correlated_group_id
- description
- candidate_origin
- status
- unresolved_questions
- created_at
- updated_at
```

Hypothesis statuses:

```text
PROPOSED
UNDER_INVESTIGATION
SUPPORTED
WEAKENED
REJECTED
INCONCLUSIVE
```

### HypothesisEvidenceLink

```text
HypothesisEvidenceLink
- hypothesis_evidence_link_id
- hypothesis_id
- evidence_id
- relationship
- source_lineage_family
- created_at
```

### Claim

```text
Claim
- claim_id
- correlated_group_id
- claim_type
- claim_text
- evidence_strength
- recommendation_status
- created_at
```

Claim types:

```text
OBSERVATIONAL
DESCRIPTIVE
COMPARATIVE
CAUSAL
RECOMMENDATION
```

### ClaimEvidenceLink

```text
ClaimEvidenceLink
- claim_evidence_link_id
- claim_id
- evidence_id
- evidence_span_id
- structured_field_locator
- relationship
- source_lineage_family
- created_at
```

Relationships:

```text
SUPPORTS
CONTRADICTS
CONTEXTUAL
CONFOUNDS
DERIVED_FROM
```

### Diagnosis

```text
Diagnosis
- diagnosis_id
- correlated_group_id
- group_revision
- revision_number
- analysis_snapshot_reference
- disposition
- completeness_band
- human_attestation
- trigger
- reason
- previous_revision_id
- published_at
```

### DiagnosisClaimMapping

```text
DiagnosisClaimMapping
- diagnosis_claim_mapping_id
- diagnosis_id
- claim_id
- display_order
```

The `human_attestation` field above is a publication-time snapshot only. Current attestation is derived from append-only Feedback, with reviewer identity and time, and never changes the published diagnosis revision.

### EvidenceCompleteness

```text
EvidenceCompleteness
- evidence_completeness_id
- correlated_group_id
- diagnosis_id
- domain
- status
- rationale
- evaluated_at
```

Compute completeness before publication, then bind its immutable snapshot to `diagnosis_id` in the publication transaction. Earlier Diagnosis revisions retain their own completeness result.

Domains:

```text
LOGS
TEST_RESULTS
BASELINE
DEPENDENCIES
RUNNER
WORKFLOW_CONFIG
SOURCE_DIFF
REGRESSION_WINDOW
```

Statuses:

```text
AVAILABLE
PARTIAL
MISSING
NOT_APPLICABLE
```

### Feedback

```text
Feedback
- feedback_id
- diagnosis_id
- user_id
- feedback_type
- comment
- created_at
```

Attestation:

```text
NOT_REVIEWED
CONFIRMED_BY_USER
REJECTED_BY_USER
PARTIALLY_CONFIRMED
```

Attestation never increases evidence strength.

## 6.9 AI execution and structured knowledge

### ModelInvocation

```text
ModelInvocation
- model_invocation_id
- group_investigation_id
- idempotency_key
- provider
- model
- request_hash
- status
- response_reference
- token_usage
- estimated_cost
- latency_ms
- created_at
- completed_at
```

Statuses:

```text
PENDING
IN_PROGRESS
COMPLETED
FAILED
OUTCOME_UNKNOWN
```

### ToolInvocation

```text
ToolInvocation
- tool_invocation_id
- group_investigation_id
- tool_name
- request_hash
- result_evidence_id
- status
- duration_ms
- created_at
```

### RepositoryMemory

```text
RepositoryMemory
- repository_memory_id
- repository_id
- failure_signature
- validated_cause_category
- applicable_paths
- dependency_constraints
- source_diagnosis_id
- supporting_evidence_ids
- lifecycle_status
- validity
- supersedes_memory_id
- created_at
- updated_at
```

Memory lifecycle:

```text
ACTIVE
STALE
SUPERSEDED
REJECTED
EXPIRED
```

Memory promotion requires a validated diagnosis or reviewed structured fact.
For v1, promotion is manual and requires a reviewed, non-fork source, retained supporting evidence, and a rule-defined validity scope. User attestation alone and a merely SUPPORTED causal claim are insufficient. Stale or deleted source evidence invalidates dependent memory.

---

# 7. Data ownership and database rules

## 7.1 Table ownership

| Module | Table families |
|---|---|
| GitHub Integration | GitHubInstallation, WebhookDelivery, ReconciliationCursor |
| Execution History | WorkflowRun, RunAttempt, JobExecution, ArtifactIngestManifest, TestIdentity, TestResult |
| Evidence Engineering | Evidence, EvidenceSpan, EnvironmentSnapshot, FailureObservation, FailureFingerprint |
| Comparison | BaselineSelection, RegressionWindow, CoChange, ComparisonResult |
| Pipeline Orchestration | Investigation, GroupInvestigation, queue-facing orchestration records |
| Investigation Engine | Hypothesis, HypothesisEvidenceLink, ModelInvocation, ToolInvocation |
| Knowledge & Retrieval | Issue, IssueSignature, IssueClusterMapping, RepositoryMemory |
| Diagnosis & Verification | Claim, ClaimEvidenceLink, Diagnosis, EvidenceCompleteness, Feedback |
| Product & Delivery | Tenant, User, Membership, Repository configuration and delivery preferences |
| Correlation | FailureCluster, ClusterObservationMapping, ClusterLineage, RunCorrelation, CorrelatedGroup, GroupClusterMapping, GroupLineage |

## 7.2 Database constraints

Implement at minimum:

- Unique GitHub installation ID.
- Unique GitHub repository ID.
- Unique workflow run and attempt number.
- Unique job ID within a run attempt.
- Unique webhook delivery ID.
- Unique TestIdentity within its repository and normalized identity.
- Unique Diagnosis revision number within a CorrelatedGroup.
- Unique artifact ID within a repository, with verified attribution before attaching test results to a job.
- Unique idempotency key for a ModelInvocation within its applicable scope.
- Valid foreign keys for all evidence and claim relationships.
- Check constraints for lifecycle and status values.
- No cross-tenant relationships.
- No published diagnosis without valid claim and evidence relationships.
- A published Diagnosis references one immutable group-membership revision and one immutable comparison/baseline snapshot.

Cross-tenant constraints require composite tenant-scoped foreign keys or checked ownership in the publishing transaction; independent UUID foreign keys alone cannot enforce them. The same transaction must lock the group revision counter and validate immutable claim links and evidence lifecycle before publication.

Use transactions for:

- Webhook persistence and atomic enqueue or outbox creation.
- Diagnosis revision publication.
- Cluster-lineage creation and successor mappings.
- Baseline-selection revision.
- Issue merge/split operations.
- Repository revocation and cancellation scheduling.

## 7.3 Indexing strategy

Initial indexes:

```text
WorkflowRun(repository_id, github_run_id)
RunAttempt(workflow_run_id, attempt_number)
JobExecution(run_attempt_id, github_job_id)
ArtifactIngestManifest(repository_id, github_artifact_id)
JobExecution(normalized_job_identity, started_at)
TestIdentity(repository_id, framework, normalized_test_path)
TestResult(test_identity_id, observed_at)
Evidence(job_execution_id, evidence_type)
Evidence(repository_id, collected_at)
FailureObservation(job_execution_id, observed_at)
FailureFingerprint(structural_fingerprint, algorithm_version)
FailureFingerprint(contextual_fingerprint, algorithm_version)
FailureCluster(run_attempt_id, job_execution_id)
RunCorrelation(source_cluster_id, target_cluster_id)
CorrelatedGroup(run_attempt_id, group_status)
BaselineSelection(job_execution_id, selected_at)
Issue(repository_id, status, last_seen_at)
IssueSignature(structural_fingerprint, fingerprint_algorithm_version)
Diagnosis(correlated_group_id, revision_number)
ModelInvocation(group_investigation_id, status)
```

Additional rules:

- Use PostgreSQL full-text search initially.
- Configure identifier-aware search for paths, snake_case, error codes, and symbols.
- Add partial indexes for active jobs and unresolved investigations where beneficial.
- Keep large log payloads in artifact storage.
- Benchmark before adding pgvector or a separate search engine.

---

# 8. Data flow: end to end

## 8.1 High-level pipeline

```text
GitHub workflow completes
          │
          ▼
Webhook received and authenticated
          │
          ▼
Persist delivery + transactional enqueue or outbox
          │
          ▼
Create or reconcile RunAttempt
          │
          ▼
Persist attempt-specific workflow and job metadata (Tier 0)
          │
          ▼
Collect failed-job evidence (Tier 2)
          │
          ├── Collect eligible successful-run metadata (Tier 1)
          │
          ▼
Raw input enters transient buffer
          │
          ▼
Pass 1: raw-text and decoded-field redaction
          │
          ▼
Parse redacted content
          │
          ▼
Extract typed observations and fields
          │
          ▼
Pass 2: structured-field redaction
          │
          ▼
Persist canonical redacted evidence and verified artifact attribution
          │
          ▼
Generate versioned fingerprints
          │
          ▼
Within-job clustering
          │
          ▼
Per-job baseline selection
          │
          ▼
Environment and test comparison
          │
          ▼
Regression-window analysis
          │
          ▼
Generate CoChange records
          │
          ▼
Cross-job correlation
          │
          ▼
Form CorrelatedGroups
          │
          ▼
Prioritize groups and allocate budgets
          │
          ├── Deterministic-only report
          │
          └── Bounded AI investigation
                    │
                    ▼
             Candidate hypotheses
                    │
                    ▼
             Candidate claims
                    │
                    ▼
             Deterministic verification
                    │
                    ▼
             Diagnosis revision
                    │
                    ▼
             Report publication
                    │
                    ▼
             CLI / static report / dashboard
```

## 8.2 Step 1 — GitHub event intake

1. Receive `workflow_run` and relevant repository and installation events. Use the completed event as a collection trigger; reconcile missed deliveries.
2. Verify `X-Hub-Signature-256`.
3. Validate installation and repository identity.
4. Deduplicate using webhook delivery ID.
5. Persist the delivery.
6. Enqueue in the same transaction if supported by the selected queue; otherwise create an outbox event in that transaction.
7. Return quickly.
8. Queue asynchronous reconciliation and collection.

Webhooks are notifications. GitHub API data is authoritative.

## 8.3 Step 2 — Run and job persistence

Persist:

- Workflow identity.
- Run ID and attempt.
- Event type and branch.
- Head, base, and merge SHAs.
- Checked-out SHA and its source, if known.
- Verification status for the checked-out SHA. GitHub's event SHA is not proof of what a custom checkout step actually used.
- Job IDs and names.
- Matrix and runner labels.
- Start and completion timestamps.
- Conclusions and cancellations.

Do not infer a cancellation reason from a generic cancelled status.
Use the attempt-specific jobs endpoint and pagination when collecting reruns; the generic run-jobs endpoint defaults to the latest execution. Snapshot attempt-specific event and SHA fields rather than updating earlier attempts in place.

## 8.4 Step 3 — Evidence collection tiers

**Tier 0: Every eligible execution**

- Workflow metadata.
- Job metadata.
- Commit metadata.
- Runner labels.
- Timestamps.
- Action references.

**Tier 1: Successful executions and selected baseline candidates**

- Targeted environment and version log sections.
- Lockfile metadata.
- Runtime and dependency information.
- Relevant environment snapshots.

**Tier 2: Failed executions and chosen cases**

- Full relevant logs.
- Selected artifacts.
- Test reports.
- Source context.
- Relevant source diffs.

Collection must be bounded by repository policy, rate limits, and evidence-retention rules.
The Gate 1 C variant requires a bounded commit diff before P3. Collect that input during the vertical slice and P2 evaluation, while reserving full baseline and regression-window work for P3.

## 8.5 Step 4 — Redaction and parsing

The processing order is fixed:

```text
Raw input
  ↓
Transient buffer
  ↓
Raw-text redaction
  ↓
Parse redacted text
  ↓
Extract typed fields
  ↓
Structured-field redaction and validation
  ↓
Canonical redacted evidence
  ↓
Persistence and indexing
```

The redactor must handle:

- Provider token patterns.
- Private keys.
- Entropy candidates.
- Organisation-specific patterns.
- Multi-line secrets.
- Chunk boundaries.
- URL-encoded and base64 forms.
- GitHub's `***` masking.

Apply the same policy to webhook fields, API metadata, artifact names, XML attributes, source diffs, and model tool results. Never log raw request bodies, exception excerpts, or provider prompts. Use streamed size and decompression limits; reject archive traversal and symlink entries; disable XML external entities and network access. Record redaction failures as quarantined evidence rather than passing them to parsers or the model.

Preserve diagnostic identifiers through typed extraction and contextual validation. Do not use blanket high-entropy exemptions.

If a secret is discovered after processing:

1. Quarantine the evidence.
2. Trace derived records through provenance.
3. Purge evidence and derivatives.
4. Rebuild indexes and affected mappings.
5. Record the incident.
6. Notify the customer to rotate the credential.
7. Check provider retention terms.

## 8.6 Step 5 — Failure parsing and fingerprints

MVP parsers:

- Python tracebacks.
- pytest output.
- JUnit XML.
- GitHub annotations and error markers.
- Generic shell exit failures.

Parsers must support explicit unsupported states and handle:

- Interleaved output.
- Truncated logs.
- Cascading errors.
- Multiple independent failures.
- Expected exceptions.
- Missing logs.

For each observation, generate:

**Structural fingerprint**

- Mechanism.
- Exception.
- Error code.
- Test identity.
- Normalized message.
- Stack frames.
- Source symbol.

**Contextual fingerprint**

Structural information plus:

- Repository.
- Job identity.
- Matrix.
- Runtime.
- Environment.

Record parser, normalization, redaction, and fingerprint algorithm versions.

## 8.7 Step 6 — Within-job clustering

Group observations conservatively using:

- Exception class.
- Error code.
- Normalized message.
- Test identity.
- Top stack frames.
- Source symbol.
- Structural fingerprint.

Do not merge on generic exceptions such as `ImportError` or `TimeoutError` alone.

Each observation retains its own evidence links.

## 8.8 Step 7 — Baseline selection

For each failed JobExecution:

1. Retrieve successful candidate jobs.
2. Apply hard eligibility filters.
3. Rank using Tier 0.
4. Check ancestry for top candidates.
5. Fetch Tier 1 evidence for selected candidates.
6. Recalculate comparability.
7. Select the best eligible candidate.
8. Persist scores, missing factors, and rationale.

If Tier 1 evidence is required, Comparison returns:

```text
NEEDS_EVIDENCE(request)
```

Orchestration schedules collection and places the run in:

```text
AWAITING_BASELINE_EVIDENCE
```

Comparison resumes when evidence arrives or the timeout expires.
Tier 0 ranking is only a retrieval shortlist. Final ranking and comparability thresholds are applied after Tier 1 collection. If a required factor remains unknown, return a specific no-baseline or low-comparability result; never fill it with a neutral score.

## 8.9 Step 8 — Environment and test comparison

Compare:

- Runner image.
- Runtime versions.
- Dependencies.
- Actions.
- Services.
- Workflow configuration.
- Test coverage.
- Test outcomes.
- Retry behaviour.

Every field returns one of:

```text
MATCH
DIFFERENT
UNKNOWN
INCOMPARABLE
```

Unknown values reduce comparability.

## 8.10 Step 9 — Regression-window analysis

The window spans:

```text
Last comparable successful execution
                  ↓
         Intermediate executions
                  ↓
First observed failing execution
```

Identify:

- Candidate commits.
- Dependency changes.
- Runner changes.
- Action updates.
- Workflow modifications.
- Runtime changes.
- Service changes.
- Source-file changes.

Non-monotonic sequences such as pass → fail → pass → fail are flagged. Missing intermediate runs leave the window broad.

A narrow window is discriminating evidence, not proof.
Record whether the commit comparison is complete. Missing commits, truncated diffs, force-pushes, or unverified checkout SHAs leave the window PARTIAL or INCOMPARABLE and cannot support a strong causal claim.

## 8.11 Step 10 — Cross-job correlation

Use comparison outputs to connect clusters when they share:

- Dependency changes.
- Runner changes.
- Action changes.
- Workflow changes.
- Regression windows.
- Failure onset across matrix legs.
- Test-level deltas.

A run's co-occurrence alone never merges clusters.

The result is a set of CorrelatedGroups.

## 8.12 Step 11 — Investigation selection

Prioritize groups using:

- Impact.
- Shared-cause signals.
- Diagnostic value.

Investigate at most three groups by default. Others are explicitly marked NOT_SELECTED or DEFERRED.

## 8.13 Step 12 — Investigation and verification

The agent:

1. Reviews observations and comparison.
2. Retrieves historical context.
3. Generates a small set of distinct hypotheses when evidence warrants them; it may abstain or return fewer than three.
4. Identifies missing evidence.
5. Uses approved read-only tools.
6. Updates the hypothesis ledger.
7. Returns typed candidate claims.

Diagnosis then validates:

- Evidence provenance.
- Evidence spans.
- Temporal precedence.
- Change-to-failure linkers.
- Confounds.
- Completeness.
- Claim strength.

## 8.14 Step 13 — Publication

Publish one revisioned Diagnosis per CorrelatedGroup.

The run-level report composes:

- Published group diagnoses.
- Deferred groups.
- Not-selected groups.
- Inconclusive groups.
- Evidence completeness.
- Missing data.
- Overall disposition.

---

# 9. Pipeline state machines

## 9.1 RunAttempt state

```text
CREATED
   ↓
COLLECTING
   ↓
CLUSTERING
   ↓
COMPARING
   ↓
CORRELATING
   ↓
AGGREGATING
   ↓
PUBLISHED
```

Exceptional states:

```text
PARTIAL
FAILED
CANCELLED
```

A run's pipeline stage moves forward only. `NEEDS_EVIDENCE` is a Comparison result, and `AWAITING_BASELINE_EVIDENCE` is an orthogonal wait reason while the stage remains COMPARING. A timeout clears the wait reason and records missing evidence. `PARTIAL`, `FAILED`, and `CANCELLED` are terminal outcomes of an attempt's initial publication cycle, not stages that later resume in place. Later evidence creates a new analysis/publication revision referencing the same immutable run attempt.

## 9.2 CorrelatedGroup state

```text
DISCOVERED
    ↓
READY
    ↓
INVESTIGATING
    ↓
VALIDATING
    ↓
PUBLISHED
```

Alternative terminal or waiting states:

```text
DEFERRED
NOT_SELECTED
INCONCLUSIVE
FAILED
CANCELLED
```

Different groups in the same run may be in different states simultaneously.
`DEFERRED` is a waiting outcome with an explicit retry eligibility time; `NOT_SELECTED` is a terminal decision for the current analysis revision. A later retry creates a new group-analysis revision rather than mutating the published one.

## 9.3 Diagnosis revisions

Create a new revision when:

- Deferred AI work completes.
- A same-SHA rerun passes or fails.
- New evidence arrives.
- The baseline is corrected.
- Fingerprint migration changes cluster membership.
- A missing snapshot arrives.
- Material user feedback arrives.

Every revision records:

- Trigger.
- Changed claims.
- Evidence links added.
- Evidence links removed.
- Previous revision.
- Reason.
- Timestamp.

Revisions are append-only except where deletion or privacy requirements override retention. New evidence after PUBLISHED creates a new analysis revision with its own baseline/comparison snapshots. The original RunAttempt and its execution facts remain unchanged. Publication must not reuse or mutate claims linked by an earlier Diagnosis.

---

# 10. Baseline-selection specification

## 10.1 Hard eligibility gates

A candidate must satisfy:

- Same repository.
- Same workflow identity.
- Compatible event and branch.
- Compatible normalized job and matrix signature.
- Successful job outcome.
- Sufficient metadata.

Define event compatibility in a policy table before implementation: for example, compare push with push on the same protected branch, and PR merge executions with the same PR workflow and target-branch context. Manual and scheduled runs need explicit rules. Branch names and job names alone are insufficient when workflow files or matrix axes change. If the checked-out SHA cannot be verified, ancestry eligibility is UNKNOWN and no ancestry-based baseline is selected.

Skipped jobs do not count as successful baselines.

For top-k candidates, use GitHub compare API ancestry when the checked-out commits are verified:

- Candidate must be strictly behind the failing SHA on the same history.
- Identical SHA goes through the same-SHA path.
- Ahead or diverged candidates are excluded.
- Timestamp is only a pre-filter.

For identical verified SHAs, run a separate same-SHA outcome and environment comparison. Do not label that comparison a regression baseline. If the compare API fails, is incomplete, or cannot represent the tested merge commit, abstain from ancestry-based selection and expose the reason.

If ancestry cannot be established, do not silently treat the candidate as eligible.

## 10.2 Ranking weights

| Factor | Weight |
|---|---:|
| Branch and event context | 20% |
| Commit proximity (`behind_by`) | 20% |
| Recency | 10% |
| Environment compatibility | 25% |
| Test coverage overlap | 15% |
| Metadata completeness | 10% |

These are candidate development-set weights, not validated production constants. First shortlist with only Tier 0 factors normalized over the Tier 0 weight total; do not apply the final 0.50 coverage rule at this stage. Then collect Tier 1 for a bounded top-k and score each candidate with the full factor set. Treat eligibility, score, and evidence coverage as separate outputs.

## 10.3 Coverage calculation

```text
coverage_fraction =
    sum(weights of available factors)
    / sum(all ranking weights)

score =
    weighted_score_over_available_factors
    × coverage_fraction
```

Initial final-selection rules:

- Below 0.50: `NO_COMPARABLE_BASELINE` (a candidate may be eligible but too poorly observed).
- 0.50 to below 0.75: eligible but `LOW_COMPARABILITY`.
- 0.75 and above: normal comparability evaluation.

Known-flaky baselines are downgraded.

Coverage is an availability fraction, not the observed test-case overlap. A candidate with high weighted coverage can still have a critical missing domain; define critical factors per comparison type and cap causal strength when they are absent. Preserve the distinction between `NO_ELIGIBLE_BASELINE` and `NO_COMPARABLE_BASELINE` in the API.

These values are initial heuristics and must be tuned on the development dataset.

## 10.4 Alternate baseline API

The agent may request:

```text
request_alternate_baseline(
    job_execution_id,
    excluded_baseline_selection_id,
    reason
)
```

Comparison applies the same hard gates and returns another eligible candidate with rationale.

The agent cannot force an ineligible baseline.

---

# 11. Investigation Engine

## 11.1 Operating model

One bounded agent investigates a CorrelatedGroup.

The agent does not:

- Schedule pipeline work.
- Change run states.
- Change baseline eligibility.
- Publish diagnoses.
- Write to repositories.
- Execute repository code.
- Create trusted memory.

## 11.2 Approved tools

| Tool | Purpose |
|---|---|
| `get_failure_context` | Retrieve observation and job context |
| `get_raw_log_section` | Retrieve an approved redacted log section |
| `inspect_baseline_logs` | Compare baseline evidence |
| `get_job_metadata` | Retrieve job execution metadata |
| `get_environment_snapshot` | Retrieve environment data |
| `get_commit_comparison` | Retrieve comparison and change-window information |
| `inspect_source` | Inspect bounded source context at exact SHA |
| `inspect_test_context` | Retrieve test-level evidence |
| `search_historical_failures` | Search validated repository history |
| `request_alternate_baseline` | Ask Comparison for another eligible candidate |

Every tool must be:

- Typed.
- Read-only.
- Bounded by size and time.
- Authorized by application code.
- Logged.
- Auditable.

`inspect_source` must enforce exact SHA, path traversal protection, symlink protection, sensitive-path denylist, size limits, and secret scanning before model submission.

## 11.3 Budget allocation

Run-attempt caps:

| Resource | Maximum |
|---|---:|
| LLM calls | 8 |
| Model/analysis time | 120 seconds |
| Tool calls | 15 |
| Groups investigated | 3 |

Allocation:

| Group | LLM calls | Tool calls | Time |
|---|---:|---:|---:|
| Highest priority | 4 | 7 | 60 sec |
| Second | 2 | 4 | 30 sec |
| Third | 2 | 4 | 30 sec |

Unused allocations return to the pool.

Persist actual token use, cost, latency, retries, and tool calls.

Daily repository and tenant caps apply independently.

## 11.4 Recovery

Before every provider call:

1. Persist ModelInvocation intent.
2. Persist idempotency key and request hash.
3. Mark invocation IN_PROGRESS.
4. Perform the provider call.
5. Persist result or failure.
6. Update budget.
7. Persist hypothesis ledger changes.

If the outcome is unknown, mark `OUTCOME_UNKNOWN`.

Rebuild context from structured records, not in-memory conversation state.

## 11.5 Budget exhaustion

When a group exhausts its budget:

- Preserve deterministic report.
- Mark the investigation DEFERRED while preserving the group's deterministic publication state.
- Set eligibility time.
- Preserve evidence nearing expiry.
- Apply queue-age limits.
- Permit manual retry within budget.

---

# 12. Diagnosis and verification

## 12.1 Claim categories

| Type | Meaning |
|---|---|
| Observational | What the execution directly showed |
| Descriptive | What a source, configuration, or environment contained |
| Comparative | What differed from a comparable baseline |
| Causal | What change caused or materially contributed to the failure |
| Recommendation | What action should be considered |

Recommendations use:

```text
PROPOSED
VALIDATED
REJECTED
```

They do not receive causal-strength labels.
`VALIDATED` means the proposed check or remediation has passed a separately recorded validation rule; it does not imply the root cause is proved. For a merely SUPPORTED causal hypothesis, use language such as "consistent with a contributing cause" and state alternatives.

## 12.2 Change-to-failure linkers

Deterministic linkers:

- Traceback/import path → module → owning package.
- Changed source file → stack frame or executed test file.
- Changed workflow step → failing step.
- Runner image or action → job that used it.

An LLM-proposed link is marked `LLM_PROPOSED`.

An unconfirmed link cannot authorize a causal claim. The causal claim remains INSUFFICIENT.
Static path or import-closure links can be incomplete or misleading under dynamic imports, generated code, and runtime resolution. Record linker rule version, input evidence, and whether the link is direct, inferred, or unconfirmed. A change that touches a stack-frame file alone is a relevance signal, not proof of causation.

## 12.3 Confound generation

Every observed CoChange in the regression window is considered a potential confound unless an explicit exclusion rule applies. Missing or unobserved changes remain an uncertainty, not an empty set of confounds.

Allowed exclusions:

1. Documentation-only or non-executed paths.
2. Dependency proven absent from the relevant resolved dependency graph and failing execution path. A missing import from the traceback alone is insufficient.
3. Workflow change affecting a different job.
4. Runner image or action not used by the failing job.

Every exclusion records a rule ID.

Exclusion rules must be benchmarked.

## 12.4 Evidence relationships

```text
SUPPORTS
CONTRADICTS
CONTEXTUAL
CONFOUNDS
DERIVED_FROM
```

Evidence links also record source-lineage family.

A log and test report from the same execution are correlated evidence, not independent corroboration.

## 12.5 Claim-strength matrix

| Claim | Supported | Strongly supported | Reproduced |
|---|---|---|---|
| Observational | Direct attributable evidence | Distinct lineage corroborates | N/A |
| Descriptive | Direct source at relevant SHA/execution | Independent corroboration | N/A |
| Comparative | Comparable baseline and failure show difference | Source and comparable execution confirm | N/A |
| Causal | Temporal precedence, present in failing context, confirmed mechanistic linker, no decisive contradiction, confounds reported; phrased as a supported explanation | One relevant non-excluded change **plus** independent discriminating evidence (such as a maintainer-supplied revert result, targeted negative control, or verified behavior that separates alternatives), no unresolved material confound, no non-monotonic window, required domains complete | Controlled intervention or reproduction |
| Recommendation | Rationale and evidence | N/A | N/A |

Unknown comparison data in a material confound category caps a causal claim at SUPPORTED. A single observed change, narrow window, or direct file-path link alone does not qualify as STRONGLY_SUPPORTED. If the linker is only inferred, cap the causal claim at INSUFFICIENT. Treat source and test reports produced by the same run as one evidence lineage unless their independence is established.

`REPRODUCED` is unavailable until an isolated reproduction subsystem exists. An ordinary rerun or LLM opinion does not qualify.

## 12.6 Evidence completeness

Each domain is independently classified:

```text
AVAILABLE
PARTIAL
MISSING
NOT_APPLICABLE
```

Domains:

- Logs.
- Test results.
- Baseline.
- Dependencies.
- Runner.
- Workflow configuration.
- Source diff.
- Regression window.

Presentation bands:

- High: all critical required domains available.
- Medium: one critical domain missing or partial.
- Low: multiple critical domains missing or materially incomplete.

## 12.7 Diagnosis and run-report dispositions

Group Diagnosis:

```text
INCONCLUSIVE
SUPPORTED
STRONGLY_SUPPORTED
REPRODUCED
```

Run-level report:

```text
INCONCLUSIVE
SUPPORTED
STRONGLY_SUPPORTED
REPRODUCED
PARTIAL
```

`PARTIAL` is a **run-report** disposition when some groups are resolved while others remain unresolved, deferred, or uninvestigated. A group Diagnosis uses INCONCLUSIVE, SUPPORTED, STRONGLY_SUPPORTED, or REPRODUCED; it does not use PARTIAL. A run-level disposition is computed from all group states and is not copied to each group.

No numeric confidence score should be presented as a substitute for evidence strength.

---

# 13. API and interaction contracts

The v1.4 architecture defines responsibilities and behaviour, but not a final HTTP route catalogue. The following is a proposed implementation contract. Route names, request shapes, and response fields should be finalized in the API specification before implementation.

## 13.1 API design principles

- Version the public API: `/api/v1`.
- Use typed Pydantic request and response models.
- Use opaque IDs.
- Use cursor pagination for history.
- Use explicit status fields.
- Return stable machine-readable error codes.
- Keep internal ORM models out of public responses.
- Enforce tenant and repository authorization on every private read.
- Enforce role-based authorization on every mutation, including enablement, backfill, retry, feedback, issue review, merge, and split.
- Do not expose unredacted evidence.
- Make long-running actions asynchronous.
- Return job or resource IDs instead of holding HTTP requests open.
- Use idempotency keys for externally retried mutations.

## 13.2 Proposed API groups

### A. GitHub integration

| Method | Route | Purpose |
|---|---|---|
| POST | `/api/v1/webhooks/github` | Receive GitHub webhook |
| GET | `/api/v1/integrations/github` | List installations |
| GET | `/api/v1/integrations/github/{id}` | Installation details |
| DELETE | `/api/v1/integrations/github/{id}` | Disconnect locally and stop collection; direct administrator to GitHub for App uninstall |

Webhook handling:

- Verify signature.
- Validate event.
- Deduplicate delivery.
- Persist delivery and queue intent atomically, using direct enqueue or an outbox.
- Return quickly.

### B. Repository management

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/v1/repositories` | List accessible repositories |
| POST | `/api/v1/repositories` | Enable repository |
| GET | `/api/v1/repositories/{id}` | Repository configuration |
| PATCH | `/api/v1/repositories/{id}` | Update policy |
| DELETE | `/api/v1/repositories/{id}` | Disable and schedule revocation handling |
| POST | `/api/v1/repositories/{id}/backfill` | Start bounded backfill |
| GET | `/api/v1/repositories/{id}/coverage` | Show history coverage and gaps |

Repository policy should include:

```text
enabled
workflow_allowlist
excluded_categories
daily_ai_budget
concurrency_limit
backfill_window_days
evidence_retention_policy
job_aliases
model_processing_enabled
delivery_workflow_allowlist
```

An installation grants the service repository access, not every tenant user access. Define a role matrix: repository readers may view reports; repository maintainers may enable collection, backfill, retry, and review issue mappings; tenant admins may change retention and model-processing policy. Revalidate GitHub repository access for private reads and mutations with a bounded cache and revoke promptly on installation or membership changes. Return a tenant-neutral 404 for unauthorized private IDs.

### C. Run history

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/v1/repositories/{id}/runs` | List workflow runs |
| GET | `/api/v1/runs/{run_id}` | Run details |
| GET | `/api/v1/runs/{run_id}/attempts` | Attempt history |
| GET | `/api/v1/attempts/{attempt_id}` | Attempt and pipeline status |
| GET | `/api/v1/attempts/{attempt_id}/jobs` | Job executions |
| GET | `/api/v1/jobs/{job_id}` | Job details |

### D. Evidence

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/v1/jobs/{id}/evidence` | List approved evidence |
| GET | `/api/v1/evidence/{id}` | Evidence metadata |
| GET | `/api/v1/evidence/{id}/spans/{span_id}` | Retrieve a redacted span |
| GET | `/api/v1/jobs/{id}/environment` | Environment snapshot |
| GET | `/api/v1/jobs/{id}/tests` | Test results and aggregates |

Large evidence payloads should be served through an authorized artifact adapter, not exposed as unrestricted storage URLs.

### E. Diagnosis and investigation

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/v1/attempts/{id}/groups` | Correlated groups |
| GET | `/api/v1/groups/{id}` | Group detail |
| GET | `/api/v1/groups/{id}/hypotheses` | Hypothesis ledger |
| GET | `/api/v1/groups/{id}/diagnoses` | Diagnosis revisions |
| GET | `/api/v1/diagnoses/{id}` | Diagnosis detail |
| POST | `/api/v1/groups/{id}/retry` | Request eligible investigation retry |
| POST | `/api/v1/diagnoses/{id}/feedback` | Record user feedback |

A retry request does not guarantee immediate execution. The server checks repository limits, group state, and remaining budget.

### F. Issues and recurrence

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/v1/repositories/{id}/issues` | List repository issues |
| GET | `/api/v1/issues/{id}` | Issue detail and history |
| GET | `/api/v1/issues/{id}/clusters` | Recurrence mappings |
| POST | `/api/v1/issues/{id}/merge` | Reviewed merge operation |
| POST | `/api/v1/issues/{id}/split` | Reviewed split operation |
| POST | `/api/v1/issues/{id}/review` | Confirm or reject candidate mapping |

Issue merge and split operations must preserve prior mappings and audit history.

### G. Reports

| Method | Route | Purpose |
|---|---|---|
| GET | `/api/v1/attempts/{id}/report` | Run-level report |
| GET | `/api/v1/groups/{id}/report` | Group-level report |
| GET | `/api/v1/attempts/{id}/report.json` | JSON report |
| GET | `/api/v1/attempts/{id}/report.md` | Markdown report |

## 13.3 Example response contracts

### Run-attempt status

```json
{
  "run_attempt_id": "uuid",
  "workflow_run_id": "uuid",
  "attempt_number": 2,
  "pipeline_stage": "COMPARING",
  "wait_reason": "AWAITING_BASELINE_EVIDENCE",
  "jobs_total": 4,
  "jobs_failed": 2,
  "groups_total": 2,
  "groups_published": 0,
  "groups_deferred": 0,
  "created_at": "timestamp",
  "updated_at": "timestamp"
}
```

### Baseline result

```json
{
  "job_execution_id": "uuid",
  "selection_status": "SELECTED",
  "baseline_job_execution_id": "uuid",
  "coverage_fraction": 0.82,
  "comparability_band": "NORMAL",
  "checked_out_sha_verification_status": "VERIFIED",
  "factor_scores": {
    "branch_event": 0.9,
    "commit_proximity": 0.8,
    "recency": 0.7,
    "environment": 0.9,
    "test_overlap": 0.8,
    "metadata": 1.0
  },
  "missing_factors": [],
  "rationale": "Comparable successful job on the same branch history."
}
```

### Diagnosis result

```json
{
  "diagnosis_id": "uuid",
  "correlated_group_id": "uuid",
  "revision_number": 3,
  "disposition": "SUPPORTED",
  "claims": [
    {
      "claim_id": "uuid",
      "type": "CAUSAL",
      "text": "The dependency update is a supported cause of the import failure.",
      "strength": "SUPPORTED",
      "evidence": [
        {
          "evidence_id": "uuid",
          "relationship": "SUPPORTS",
          "span_id": "uuid"
        },
        {
          "evidence_id": "uuid",
          "relationship": "CONFOUNDS",
          "span_id": "uuid"
        }
      ]
    }
  ],
  "completeness": {
    "logs": "AVAILABLE",
    "test_results": "AVAILABLE",
    "baseline": "AVAILABLE",
    "dependencies": "AVAILABLE",
    "runner": "PARTIAL",
    "workflow_config": "AVAILABLE",
    "source_diff": "AVAILABLE",
    "regression_window": "AVAILABLE"
  },
  "human_attestation": "NOT_REVIEWED"
}
```

These examples illustrate response shape, not final production schemas. The diagnosis example's `span_id` is backed by `ClaimEvidenceLink.evidence_span_id`; the publisher verifies that each span resolves to the cited redacted evidence version. `human_attestation` reflects feedback at response time and is not a mutable property of the published revision.

## 13.4 Error contract

Use stable error codes, for example:

```text
UNAUTHENTICATED
FORBIDDEN
RESOURCE_NOT_FOUND
REPOSITORY_DISABLED
INSTALLATION_REVOKED
INVALID_STATE_TRANSITION
BASELINE_NOT_AVAILABLE
EVIDENCE_EXPIRED
EVIDENCE_NOT_AUTHORIZED
BUDGET_EXHAUSTED
INVESTIGATION_NOT_RETRYABLE
IDEMPOTENCY_CONFLICT
RATE_LIMITED
INTERNAL_ERROR
```

Do not disclose whether another tenant owns a private resource.

## 13.5 CLI interactions

The CLI is the first user-facing delivery surface.

Proposed commands:

```bash
traceroot auth login

traceroot repositories list
traceroot repositories enable OWNER/REPO
traceroot repositories status OWNER/REPO

traceroot runs list OWNER/REPO
traceroot runs inspect RUN_ID
traceroot runs analyse RUN_ID

traceroot report RUN_ID
traceroot report RUN_ID --format json
traceroot report RUN_ID --format markdown

traceroot issues list OWNER/REPO
traceroot issues inspect ISSUE_ID

traceroot feedback DIAGNOSIS_ID
```

CLI behaviour:

- `analyse` requests or retrieves an analysis; it does not rerun GitHub workflows.
- Long-running work returns a tracking ID and supports bounded polling.
- `report` retrieves the latest published revision.
- The CLI never prints secrets or unredacted logs.
- Exit codes distinguish successful diagnosis, inconclusive diagnosis, pending analysis, and operational failure.

## 13.6 GitHub follow-up workflow interaction

The delivery workflow runs in the user's repository.

It is an optional integration. It must be installed on the default branch as a trusted `workflow_run` consumer, use minimal `GITHUB_TOKEN` permissions, avoid checkout or execution of the triggering run's code and artifacts, and render only already-redacted report text. It should never download an untrusted test artifact merely to display a summary.

It:

1. Receives the completed workflow-run context.
2. Authenticates using GitHub Actions OIDC.
3. Requests the TraceRoot report for the target run and attempt.
4. Waits for a bounded interval, such as 180 seconds.
5. Writes the report or pending status to `GITHUB_STEP_SUMMARY`.
6. Links to the TraceRoot report for later revisions.

The summary belongs to the follow-up workflow's own run, not the original failed workflow page.

TraceRoot validates:

- OIDC issuer.
- Audience.
- Repository.
- Workflow.
- Ref.
- Target run ID belongs to the same repository.
- Repository-level authorization.
- The numeric repository ID, delivery workflow identity and workflow SHA, event type, and current installation state.

Sanitize all log-derived content before rendering.
The OIDC token's `run_id` and `run_attempt` identify the **delivery** workflow, not the failed source run. A caller-supplied target run ID is therefore not attested by OIDC. The report endpoint must treat the token as bounded repository-scoped access, independently verify target-run membership, and apply a report-sensitivity policy. If source-run binding is required, design and test a separate trusted binding mechanism before enabling that mode. Reject fork-controlled workflow identities and unapproved workflow refs. Do not claim that OIDC alone proves the source run relationship.

---

# 14. External interactions and trust boundaries

## 14.1 GitHub

Read-only GitHub App in v1.

Responsibilities:

- Fetch workflow and job metadata.
- Fetch logs and artifacts.
- Fetch commit and compare data.
- Fetch source context at exact SHA.
- Reconcile missing events.
- Perform bounded backfill.

Webhooks are not the source of truth.
Use attempt-specific job queries for reruns. Artifact APIs list artifacts for a workflow run; ingestion must establish attempt and producer association separately before attaching a report to a job.

## 14.2 Model provider

Gemini is accessed through a model gateway.

The gateway owns:

- Provider configuration.
- Model selection.
- Request validation.
- Token and cost tracking.
- Timeouts.
- Retry rules.
- Invocation persistence.
- Redacted-context enforcement.

Before sending proprietary logs or source, review provider retention, training, region, deletion, and incident terms and record the approved configuration. Model processing of private repositories is default-off until a tenant admin enables it. Enforce the policy at the gateway for every invocation and tool result, including retries and stored response references. A disabled or unavailable model yields the deterministic report.

## 14.3 Artifact storage

Storage adapter responsibilities:

- Store large redacted evidence.
- Retrieve authorized spans.
- Enforce expiry.
- Support deletion.
- Record content hashes.
- Avoid public, permanent URLs.

## 14.4 PostgreSQL

PostgreSQL is the source of truth for:

- Domain entities.
- State transitions.
- Evidence metadata.
- Claim and diagnosis history.
- Job state.
- Budgets.
- Audit records.

The queue library does not replace domain state.

---

# 15. Security, privacy and retention

## 15.1 Authorization

Every private read checks:

1. User authentication.
2. Tenant membership.
3. GitHub identity association.
4. Repository access.
5. Installation validity.

Every mutation additionally checks the action's required role. Bind user identity to a stable GitHub numeric account ID, not email or login. Recheck access on installation and membership change; cache failures fail closed. Background jobs use installation-scoped service authority and cannot inherit a user's stale session.

PostgreSQL row-level security is defence in depth, not a replacement for application authorization.

## 15.2 Untrusted content

Treat all of the following as hostile input:

- Logs.
- Test output.
- Source files.
- Workflow YAML.
- Artifacts.
- PR descriptions.
- Commit messages.
- Test names.
- Retrieved historical content.

Prompt injection must not grant additional tool permissions.
Escape or safely render untrusted text in Markdown and HTML reports, API-backed views, and `GITHUB_STEP_SUMMARY`. Disable raw HTML in Markdown rendering and avoid constructing links from untrusted URLs without validation. A redacted string can still contain markup or instructions.

## 15.3 Source inspection

Source inspection must:

- Use exact checked-out SHA.
- Never silently substitute PR head for a merge SHA.
- Apply path and size limits.
- Prevent traversal and symlink escape.
- Deny sensitive paths.
- Redact and scan before model submission.

If the exact tested checkout cannot be verified, mark source inspection INCOMPARABLE rather than silently substituting the event head SHA. For synthetic merge commits, collect required context while it remains accessible and record retrieval failures explicitly.

Capture the tested diff and relevant file content at collection time where the synthetic merge ref may no longer be retrievable.

## 15.4 Retention

Evidence lifecycle:

```text
RETAINED
EXPIRED
DELETED
```

When evidence expires:

- Citations remain visible as expired references.
- The report must not imply the content is still retrievable.
- Derived knowledge must respect its source validity and retention policy.

Deletion requirements propagate to:

- Original evidence.
- Derived evidence.
- Search indexes.
- Fingerprint mappings where required.
- Repository memories.
- Stored model-context artifacts where applicable.

## 15.5 Uninstall and revocation

On installation revocation:

1. Stop new collection.
2. Cancel pending jobs where possible.
3. Revoke credentials.
4. Apply retention and deletion policy.
5. Remove derived knowledge where required.
6. Record the revocation event.

Define the customer-facing retention choice at installation time: immediate purge or an explicit limited retention period after revocation. Specify backups, queue payloads, model-context references, and audit tombstones in the deletion SLA. Revocation alone does not imply that provider-side model copies can be erased; the model-processing policy must disclose this limit.

---

# 16. Durable jobs and recovery

## 16.1 Queue choice

Use a maintained PostgreSQL-backed job library.

Procrastinate is the candidate, subject to a build-time review of maintenance, transaction integration, lease recovery, retries, and operational behaviour.

Do not build a generic queue. During P0, test whether the selected library can enqueue in the same PostgreSQL transaction as domain state. If it can, use direct transactional enqueue for those transitions. If it cannot, use the outbox and an idempotent dispatcher. Do not keep both paths without a demonstrated need.

## 16.2 Transactional outbox

Use the outbox pattern when domain state and scheduling must be atomic and the queue cannot join the same transaction.

Example:

```text
BEGIN;

INSERT INTO webhook_delivery (...);

INSERT INTO outbox_event (
    event_type,
    aggregate_id,
    payload
);

COMMIT;
```

A dispatcher publishes the event to the durable queue.

Delivery is at-least-once.

Every repeatable internal side effect must be idempotent. Model-provider calls cannot be assumed exactly-once; persist intent, cap retries and duplicate cost, and reconcile unknown outcomes where the provider supports it.

## 16.3 Durable commands

```text
collect_run
collect_job_evidence
collect_environment_snapshot
select_baseline
cluster_failures
compare_job
analyse_regression_window
correlate_clusters
form_correlated_groups
investigate_group
validate_claims
publish_diagnosis
reconcile_repository
backfill_repository
```

## 16.4 Retry and failure policy

- Bounded retries.
- Exponential backoff with jitter.
- Per-repository concurrency.
- Installation-level GitHub request budgets.
- Dead-letter handling.
- Lease recovery.
- Idempotency keys.
- Explicit permanent and transient error classes.

Do not retry invalid credentials, revoked installations, unsupported evidence, or deterministic validation failures indefinitely.

---

# 17. Evaluation and product gates

Evaluation begins in P0, not after the product is built.

## 17.1 Dataset

Target 80 incident-level labelled cases for the first evaluation; the originally proposed 50-case target would serve as a pilot and is too small to assess rare abstention and unsafe-claim failures:

| Category | Cases |
|---|---:|
| Code/build/test regressions | 20 |
| Dependency/configuration | 10 |
| Environment/runner | 10 |
| Flaky failures | 10 |
| Network/external service | 7 |
| Workflow/permissions/CI setup | 5 |
| Ambiguous/insufficient evidence | 18 |
| **Total** | **80** |

Include:

- Failures without relevant repository changes.
- Multiple plausible causes.
- Multiple failing jobs.
- Parser misses.
- Passing reruns.
- Missing artifacts.
- Non-monotonic windows.

Historical logs alone do not establish causal ground truth.

Ground truth should use confirmed fixes, reproductions, controlled changes, and repeated same-SHA outcomes.
Label the strength and provenance of ground truth. Keep genuinely unresolved cases as insufficient evidence; do not manufacture a single cause. Blind adjudicators to model variant output. Add a separate fixed adversarial suite for secret-bearing logs, hostile artifacts, prompt injection, missing baselines, fork PRs, and cross-tenant access.

## 17.2 Splits and trials

- 48 development cases.
- 32 held-out cases, grouped by repository and incident family and separated in time where possible.
- Prevent the same recurring issue, near-duplicate log, or post-fix revision from crossing the split.
- At least three trials per held-out case and model variant; development trials may be reduced during iteration.
- Report counts and uncertainty intervals.
- Treat repeated trials as model-variance measurement, not independent incidents.

Pre-register exact scoring rubrics, the unit of analysis, abstention labels, cost ceilings, latency percentiles, and escalation criteria before opening the held-out set. Paired comparisons should report per-case wins, losses, and ties with an uncertainty interval. With 32 held-out cases, these gates are directional product decisions, not proof of population-wide accuracy or safety.

## 17.3 Variants

| Variant | Input |
|---|---|
| A | Raw logs |
| B | Parsed logs |
| C | Parsed logs plus commit diff |
| D | Parsed logs plus baseline comparison |
| E | D plus historical knowledge |
| F | E plus approved tools |

Also compare against GitHub native output and human time-to-diagnosis.
Run variants with the same case snapshot and redaction policy. Keep historical knowledge and retrieval indexes isolated from held-out incidents and their later fixes. The full six-variant, three-trial, 80-case matrix would require 1,440 model runs; estimate its cost and use staged evaluation before committing to it.

## 17.4 Gates

**Gate 1 — After P2: development decision**

B or C must beat A by at least 10 percentage points in paired development-set root-cause accuracy, or reduce confident-but-wrong diagnoses, at acceptable cost.

Use the paired result to decide whether parsing is worth carrying forward; report the numerator and denominator behind the percentage-point difference. A 10-point change on 48 cases is only about five cases, so do not treat the threshold alone as conclusive. The C variant's commit-diff input must already be collected and frozen for this gate.

**Gate 2 — After P3: development decision**

D should beat A by at least 15 percentage points on cases with eligible baselines, without increasing confident-but-wrong diagnoses. Correct baseline selection should reach at least 80% of annotated cases. Report the eligible-case denominator and failure modes. If fewer than 30 independently labelled cases have an eligible baseline, treat the result as exploratory and extend the corpus before claiming this gate is met.

Otherwise simplify or revise comparison.

**Gate 3 — After P6: held-out release decision**

- Review every held-out causal claim and every adversarial case; no observed critical unsupported or cross-tenant disclosure is acceptable in that sample.
- Score abstention separately on the 18 insufficient-evidence cases and publish its denominator and uncertainty.
- All citations in sampled reports resolve to the correct redacted evidence version or are explicitly expired.
- Cost and latency meet the pre-registered per-run and percentile ceilings.
- Redaction and authorization pass their fixed security suites before any model processing of private repositories.

A failed gate means simplify or revise. It does not mean automatically proceeding.
Do not tune on the held-out set after Gate 3. If a design change follows a held-out failure, create a new held-out cohort for the next release decision. Zero observed severe failures in a small suite does not establish zero real-world risk.

## 17.5 Metrics

- Root-cause accuracy.
- Correct abstention.
- Confident-but-wrong rate.
- Job and test localization.
- Evidence recall.
- Claim-evidence validity.
- Confound detection.
- Citation integrity.
- Redaction recall.
- Redaction false-positive rate.
- Parse stability under redaction.
- Cost per run and group.
- Latency.
- Duplicate investigation rate.
- Recovery correctness.
- Issue-matching precision.
- Causal-strength distribution.

---

# 18. Implementation roadmap

One developer, focused days, no reproduction sandbox.

Annotation is a parallel workstream and a critical-path dependency for evaluation.

| Phase | Deliverable | Estimate |
|---|---|---:|
| P0 | Thin collector, attempt identity, transactional job skeleton, auth/redaction boundaries, evaluation setup | 6–9 days |
| P1 | Run/job history, reconciliation, Tier 0 | 5–8 days |
| P2 | Redaction, Python/test parsing, fingerprints, clustering | 9–13 days |
| Gate 1 | Compare A vs B and C | Evaluation work |
| P3 | Baselines, snapshots, test deltas, regression windows | 9–13 days |
| Gate 2 | Compare A vs D | Evaluation work |
| P4 | Cross-job correlation, groups, issues | 6–9 days |
| P5 | Production recovery, budgets, dead letters, and fault injection | 6–9 days |
| P6 | Bounded investigation and claim verification | 8–12 days |
| P7 | Complete CLI/report UX; optional OIDC delivery and dashboard only if justified | 6–9 days |
| P8 | Security qualification and held-out evaluation completion | 7–10 days |
| Annotation | 80 cases, labels, spans, confounds, fixtures, evaluator | 25–40 days |

**Planning estimate: 62–92 focused implementation days plus 25–40 annotation days, or 87–132 labor days if additive.** Gate execution, recruitment, integration delays, and operations are not yet estimated. Annotation may run in parallel, so labor days are not calendar duration.

This is a floor, not a delivery guarantee.

It increases with additional parser families, extensive manual root-cause work, slow backfill, enterprise-grade isolation, complex retention, fault-injection environments, or a reproduction sandbox.

## 18.1 First vertical slice

The first vertical slice is pipeline validation, not product proof.

Scope:

- One repository.
- One workflow.
- One successful run.
- One failed run.
- One failing job.
- One dependency ecosystem.

Implement:

1. Ingest run and job metadata.
2. Collect Tier 0.
3. Collect environment evidence.
4. Parse the failure.
5. Redact and fingerprint.
6. Select a baseline.
7. Compare.
8. Produce a deterministic report.
9. Compare raw-log LLM output with structured evidence.

One case cannot prove that comparison improves diagnosis generally. The pilot and 80-case evaluation inform the gates; neither is a substitute for later field validation.

---

# 19. Repository structure

```text
traceroot/
│
├── apps/
│   ├── api/
│   │   ├── routes/
│   │   ├── dependencies/
│   │   └── main.py
│   │
│   ├── worker/
│   │   ├── tasks/
│   │   ├── dispatch/
│   │   └── main.py
│   │
│   └── cli/
│
├── modules/
│   ├── github_integration/
│   │   ├── domain/
│   │   ├── application/
│   │   ├── infrastructure/
│   │   └── contracts/
│   │
│   ├── execution_history/
│   ├── evidence/
│   ├── comparison/
│   ├── orchestration/
│   ├── investigation/
│   ├── knowledge/
│   ├── diagnosis/
│   └── delivery/
│
├── platform/
│   ├── database/
│   ├── jobs/
│   ├── outbox/
│   ├── artifacts/
│   ├── model_gateway/
│   ├── security/
│   ├── observability/
│   └── configuration/
│
├── contracts/
│   ├── commands/
│   ├── events/
│   ├── schemas/
│   └── errors/
│
├── migrations/
│
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── contract/
│   ├── recovery/
│   ├── security/
│   ├── evaluation/
│   └── fixtures/
│
├── scripts/
│
├── docs/
│   ├── architecture/
│   ├── decisions/
│   ├── api/
│   ├── data-model/
│   ├── security/
│   ├── evaluation/
│   └── operations/
│
├── pyproject.toml
├── alembic.ini
├── docker-compose.yml
└── README.md
```

Recommended stack:

- Python 3.12.
- FastAPI.
- Pydantic v2.
- SQLAlchemy 2.
- Alembic.
- PostgreSQL.
- Maintained PostgreSQL-backed queue.
- Next.js and TypeScript for the later dashboard.
- Gemini behind a model abstraction.
- PostgreSQL full-text search.
- Object/file storage behind an adapter.
- Pytest.
- OpenTelemetry.
- import-linter.
- Docker Compose.

---

# 20. Decision log

This section distinguishes v1.4 decisions from implementation choices that still need validation.

## 20.1 Locked architectural decisions

The rows below retain the original v1.4 decision identifiers. ADR-024, ADR-025, and ADR-028 have proposed corrections in this revision; confirm those changes against the owning architecture record before treating them as locked.

| ID | Decision | Resolution | Rationale |
|---|---|---|---|
| ADR-001 | Deployment topology | Modular monolith | Avoid premature distributed-system complexity |
| ADR-002 | Runtime processes | API and worker | Separate request handling from durable pipeline work |
| ADR-003 | Database | PostgreSQL | Domain state, queue integration, search |
| ADR-004 | Orchestration identity | RunAttempt | A rerun is a distinct execution |
| ADR-005 | Diagnostic identity | CorrelatedGroup | Related clusters may share one cause |
| ADR-006 | Recurrence identity | Issue | Stable repository-scoped identity |
| ADR-007 | Test history | TestIdentity | Test outcomes have independent history |
| ADR-008 | Fingerprint semantics | Versioned attributes | Avoid unstable identity based on matching algorithms |
| ADR-009 | Cluster migration | Successor lineage | Preserve published history |
| ADR-010 | MVP CI provider | GitHub Actions | Narrow integration scope |
| ADR-011 | MVP language | Python | Limit parser and dependency complexity |
| ADR-012 | Test report | pytest/JUnit | Enables test-level comparison |
| ADR-013 | Dependency family | pip plus explicit dependency-declaration formats; lockfile parsers by allowlist | Narrow environment analysis without treating declarations as installed state |
| ADR-014 | Redaction | Before parsing and after extraction | Prevent raw secret exposure |
| ADR-015 | Evidence persistence | Redacted-only by default | Reduce sensitive-data retention |
| ADR-016 | Baseline | Per-job, two-phase | Compare equivalent execution contexts |
| ADR-017 | Ancestry | Required for top candidate selection | Timestamps are insufficient |
| ADR-018 | Same-SHA rerun | Intermittency signal | Not a conventional baseline |
| ADR-019 | Baseline coverage | 0.50 minimum, low-comparability below 0.75 | Allow useful comparison while exposing uncertainty |
| ADR-020 | Cross-job correlation | After comparison | Correlation needs change and environment evidence |
| ADR-021 | Investigation unit | CorrelatedGroup | One group may contain multiple related clusters |
| ADR-022 | Agent architecture | One bounded agent | Limit cost and complexity |
| ADR-023 | Model authority | Propose only | Application code owns decisions |
| ADR-024 | Queue | Maintained PostgreSQL queue; outbox if atomic enqueue is unavailable | Avoid custom queue implementation and unnecessary dual scheduling |
| ADR-025 | Delivery | Optional separate follow-up workflow | GitHub summary belongs to its own run; CLI/static report is sufficient for core MVP |
| ADR-026 | GitHub permissions | Read-only App in v1 | Reduce permissions and installation friction |
| ADR-027 | Causal strength | Deterministic rules | Avoid unsupported model confidence |
| ADR-028 | Strong causal support | One relevant non-excluded change plus independent discriminating evidence | A narrow window alone cannot establish cause |
| ADR-029 | Reproduction | Deferred | Requires an isolated reproduction subsystem |
| ADR-030 | Knowledge | Structured validated memory | Prevent unverified explanation promotion |
| ADR-031 | Search | PostgreSQL FTS first | Avoid unproven vector infrastructure |
| ADR-032 | UI sequence | CLI and static reports first | Deliver value before dashboard complexity |
| ADR-033 | Evaluation | Held-out dataset and pre-registered gates | Prevent subjective success criteria |
| ADR-034 | MVP exclusions | No code execution or autonomous fixes | Keep product read-only and bounded |

## 20.2 Proposed implementation decisions

These are reasonable starting points, not locked v1.4 requirements.

| ID | Proposed choice | Validation required |
|---|---|---|
| ADR-P01 | UUID primary keys | Confirm consistency and indexing overhead |
| ADR-P02 | `/api/v1` REST API | Validate CLI and dashboard needs |
| ADR-P03 | Cursor pagination | Confirm expected history-query patterns |
| ADR-P04 | Pydantic schemas per module | Verify contract ownership |
| ADR-P05 | Separate module ORM metadata | Validate Alembic migration approach |
| ADR-P06 | Artifact storage adapter | Select actual provider and deletion guarantees |
| ADR-P07 | Explicit evidence-span table | Validate span resolution and storage cost |
| ADR-P08 | Dedicated outbox table if needed | Validate queue transaction integration first |
| ADR-P09 | JSONB for selected structured metadata | Avoid using JSONB for core relational identity |
| ADR-P10 | PostgreSQL RLS | Test tenant isolation and connection-pool behaviour |
| ADR-P11 | Structured logs and OpenTelemetry | Define trace and sensitive-data policy |
| ADR-P12 | Repository-scoped API rate limits | Tune against actual GitHub usage |

## 20.3 Open decisions requiring experiments

1. Exact parser fixture coverage and supported pytest output variants.
2. Cluster similarity thresholds and merge/split rules.
3. Test identity normalization for parametrized and renamed tests.
4. Baseline ranking weights and thresholds.
5. GitHub compare API cost and ancestry failure behaviour.
6. Environment extraction coverage from real successful runs.
7. Redaction recall versus diagnostic information loss.
8. Change-to-failure linker coverage.
9. Confound exclusion precision.
10. Queue library recovery and transaction semantics.
11. Object-storage retention and deletion guarantees.
12. OIDC behaviour for fork PRs and workflow identity validation.
13. Whether the dashboard adds enough value after CLI delivery.
14. Exact GitHub App permissions and which PR/workflow metadata endpoints are needed.
15. Attempt and producer attribution for JUnit artifacts in matrix and rerun workflows.
16. How to verify the actually checked-out SHA when workflows use custom checkout logic.
17. Delivery workflow identity allowlist and whether repository-scoped report access is acceptable.
18. Tenant model-processing policy, provider retention terms, and deletion SLA.
19. Pre-registered per-run cost ceiling, latency percentile target, and minimum acceptable abstention score.
20. Exact dependency declaration and lockfile formats supported in the MVP, with representative fixtures.

## 20.4 Decisions required before coding the vertical slice

| Decision | Proposed default | Verification artifact |
|---|---|---|
| Attempt/job attribution | Reject ambiguous artifacts; require run/attempt/job manifest | Two-attempt matrix fixture with no cross-attempt test leakage |
| Checked-out SHA | UNKNOWN unless verified from the execution or trusted workflow evidence | PR merge and custom checkout fixtures |
| Queue atomicity | Direct transactional enqueue if supported, otherwise outbox | Kill-and-retry integration test |
| Private model processing | Disabled until tenant admin opts in | Gateway policy test including retry and tool-result paths |
| GitHub summary | Optional repository-scoped delivery | Security review of `workflow_run` and OIDC target handling |
| Causal strength | Unique relevant change plus independent discriminator | Labelled counterexample with one coincident change |
| Release gate thresholds | Freeze before held-out evaluation | Dated evaluation protocol with cost, latency, safety, and abstention rubrics |

---

# 21. Risks and mitigation

| Risk | Consequence | Mitigation |
|---|---|---|
| False-positive clustering | Unrelated failures share one diagnosis | Conservative clustering and labelled merge/split tests |
| False issue recurrence | Historical cause contaminates current diagnosis | Candidate mappings and contextual validation |
| Poor baseline selection | Misleading comparisons | Hard gates, ancestry, coverage penalty, evaluation |
| Incomplete environment extraction | Missing confounds | Explicit UNKNOWN states and completeness |
| Redaction misses | Secret exposure | Two-pass redaction, adversarial fixtures, incident runbook |
| Redaction overreach | Lost diagnostic identifiers | Typed extraction and preservation tests |
| Weak linkers | Unsupported causal claims | Claim strength remains INSUFFICIENT |
| Excessive confounds | Few strong causal claims | Measure distribution; do not relax rules without evidence |
| JUnit adoption | Reduced test-level functionality | Show missing prerequisites and degrade gracefully |
| GitHub rate limits | Incomplete history | Shared installation budget and bounded backfill |
| Queue duplicate delivery | Duplicate processing | Idempotent internal side effects and atomic queue intent |
| Unknown model outcome | Duplicate paid invocation | Persist invocation intent and bound retries |
| Fork PR prompt injection | Unsafe reasoning or memory | Treat content as hostile and restrict memory promotion |
| Evidence expiry | Broken report citations | Explicit expiry status and retention-aware reporting |
| Overbuilt dashboard | Delayed core product | CLI and static reports first |
| Evaluation leakage | Inflated apparent performance | Held-out cases and time-based splits |

---

# 22. Definition of done

TraceRoot MVP is not complete merely because it can ingest logs and produce an LLM explanation.

It is ready for an initial release only when:

## Collection

- GitHub webhook authentication works.
- Delivery deduplication works.
- Reconciliation recovers missed events.
- Run attempts and jobs are persisted correctly.
- Backfill is bounded and resumable.
- GitHub request budgets are enforced.

## Evidence

- Raw text is redacted before parsing.
- Extracted fields are redacted again.
- Parsers have fixture corpora.
- Fingerprints are versioned.
- Evidence spans resolve.
- Expiry and deletion work.
- No unredacted evidence reaches the model.

## Comparison

- Baseline eligibility is deterministic.
- Ancestry is checked.
- Same-SHA reruns are handled separately.
- Tier 1 evidence requests resume comparison.
- Missing values remain UNKNOWN.
- Baseline rationale is persisted.
- Regression windows and CoChanges are generated.

## Correlation

- Within-job clusters are conservative.
- Cross-job correlation uses comparison outputs.
- CorrelatedGroups are persisted.
- Cluster lineage survives migrations.
- Issue merge/split operations preserve history.

## Investigation

- Only approved tools are callable.
- Budgets are enforced at run level.
- Model invocations are durable.
- Unknown outcomes are handled.
- Hypothesis state is recoverable.
- The model cannot publish diagnoses.

## Verification

- Claims have evidence links.
- Provenance is preserved.
- Change linkers are deterministic or explicitly unconfirmed.
- Confounds are generated and handled.
- Strength rules are tested.
- Unsupported causal claims are rejected.
- Diagnosis revisions are append-only.

## Product

- CLI can retrieve runs and reports.
- JSON and Markdown reports are available.
- Pending and partial states are clear.
- Citations and evidence spans work.
- User feedback is stored separately from evidence strength.
- If optional OIDC delivery is enabled, source-run authorization and delivery-workflow trust are validated; otherwise this is not an MVP completion criterion.

## Evaluation

- Dataset and labels exist.
- Held-out cases remain isolated.
- Gates are pre-registered.
- Confident-but-wrong outcomes are measured.
- Cost and latency are measured.
- Failed gates lead to simplification or revision.

---

# 23. Immediate execution plan

Do not begin by implementing all nine modules in parallel.

The first implementation sequence should be:

1. **Freeze the v1.4 domain vocabulary.** Finalize identities, ownership, states, and relationships.
2. **Create the database specification.** ER diagram, constraints, indexes, table ownership, and migration sequence.
3. **Define module contracts.** Public service interfaces, Pydantic schemas, commands, and events.
4. **Define the pipeline contract.** State transitions, payloads, idempotency, retries, and recovery.
5. **Build the minimum collector.** Capture real successful and failed GitHub Actions executions.
6. **Start annotation immediately.** Build the evaluation corpus while collection and parsing are implemented, and keep held-out incident families isolated.
7. **Implement redaction and parsing.** Do not integrate AI before the evidence pipeline is trustworthy.
8. **Implement clustering and baseline comparison.**
9. **Run Gate 1 and Gate 2 before adding further complexity.**
10. **Implement correlation, bounded investigation, and deterministic verification only after the earlier gates justify them.** Keep a deterministic report available throughout.

The P0 thin slice must include durable job submission and retry identity, minimal API authorization, a redacted evidence path, and a basic CLI/static report. P5 then hardens recovery and operations. This avoids making the P0–P4 pipeline depend on infrastructure scheduled for P5.

The first concrete engineering deliverable should be the **TraceRoot v1.4 Database and Domain Specification**, followed by the **Module Contracts and Pipeline State Specification**.

The implementation objective is not to build the largest possible diagnostic system. It is to establish, through measured evidence, that each additional layer improves the accuracy, defensibility, and usefulness of CI failure diagnosis.
