# TraceRoot plan review

> Historical v1.1 review. [The issue register](docs/Issue-Register.md) tracks closure and acceptance. Its artifact-manifest recommendation has been narrowed: [the current Evidence contract](docs/03-evidence.md) proposes job-authenticated direct submission and keeps ordinary GitHub artifacts run-associated.

**Reviewed:** 26 November 2026  
**Input:** Product, Architecture and Engineering Plan v1.0 (pasted text)  
**Output:** [TraceRoot Engineering Plan v1.1](TraceRoot-Engineering-Plan-v1.1.md)

This is a design review, not a code or deployment audit. The workspace contained no implementation or v1.4 architecture record, so the review evaluates the supplied plan and marks proposed changes to its “locked” decisions for confirmation.

## Highest-priority findings

| Priority | Original section | Defect or ambiguity | Correction in v1.1 |
|---|---|---|---|
| Critical | 9.1, 8.8 | Run state is declared monotonic but moves COMPARING → AWAITING → COMPARING. The same field also mixes execution, waiting, and publication outcomes. | Keep a monotonic pipeline stage, separate wait reason and terminal outcome, and create new analysis revisions for late evidence. |
| Critical | 6.8, 12.5, 20.1 | The original STRONGLY_SUPPORTED rule can be satisfied by one relevant change with no known confound. That is still correlation, especially when collection is incomplete. | Require an independent discriminator in addition to a mechanistic link and confound review; cap claims when relevant evidence is unknown. ADR-028 needs confirmation. |
| Critical | 6.2–6.3, 8.3–8.4 | Test artifacts are attached to jobs and attempts without an attribution contract. A rerun or matrix job can contaminate history. GitHub lists jobs by attempt, while the run-jobs endpoint defaults to the latest execution; artifact listing is run-scoped. | Add attempt-specific job collection, an ingestion manifest, verified artifact attribution, and an ambiguous-artifact outcome. |
| Critical | 13.6, 15 | A follow-up workflow's OIDC token identifies the delivery run. It does not attest the caller-supplied failed source run. The plan's listed OIDC checks therefore do not establish target-run binding. `workflow_run` also creates a privileged boundary for untrusted upstream content. | Make delivery optional, use a trusted default-branch workflow with minimal permissions and no untrusted checkout, treat OIDC as repository-scoped access, and verify the target independently. ADR-025 needs confirmation. |
| High | 10.1–10.3, 8.8 | Tier 0 ranking uses a score whose weights include environment and test overlap, which are not fetched until Tier 1. A 0.50 coverage threshold can reward a weak candidate. Event and branch compatibility are undefined. | Split retrieval shortlisting from final scoring, make eligibility/coverage/score distinct, define event-context policy, and distinguish no eligible from no comparable baseline. |
| High | 6.8, 9.3, 13.3 | Published diagnosis revisions are append-only, but claim links, group membership, completeness, and attestation are not bound to a publication snapshot. The response cites `span_id`, which the logical ClaimEvidenceLink lacked. | Add span/locator links, immutable group revisions and analysis snapshots, revision-specific completeness, and feedback-derived current attestation. |
| High | 6.3, 8.9 | The TestResult table suggests complete test history, while the storage policy omits successful rows. Standard JUnit-compatible XML also does not guarantee retry or pytest `xfail` semantics. | Add per-job compressed pass manifests and parser capability states; report retries and special outcomes as UNKNOWN unless encoded. |
| High | 2.1, 6.4, 20.1 | “pip / pyproject lockfiles” conflates dependency declarations, lockfiles, and installed packages. A `pyproject.toml` file is not itself a lockfile, and a requirements file may contain ranges. | Name supported declaration and lock formats explicitly, retain file hash/SHA provenance, and require install evidence before claiming resolved versions. |
| High | 17 | A 50-case corpus with only three ambiguous cases cannot meaningfully assess abstention. The development gate thresholds represent only a few incidents, and eligible-baseline denominators may be smaller still. Repeated trials are correlated. | Expand the target to 80 incident-level cases, increase insufficient-evidence cases, isolate incident families across splits, pre-register rubrics, and report paired counts and uncertainty. Gate 2 requires at least 30 independently labelled eligible-baseline cases to be more than exploratory. |
| High | 18, 23 | P5 schedules orchestration after P0–P4 already depend on durable jobs and recovery; P7 schedules first CLI/report UX after the core investigation. P8 defers security to the end. | Put a thin job, authorization, redaction, and deterministic report path in P0; use P5 and P8 for hardening and qualification. |
| High | 5.6, 6.8, 12.7 | `PARTIAL` describes a run with mixed group outcomes but is listed as a group Diagnosis disposition. Recommendation `VALIDATED` has no defined meaning. | Separate run-report and group dispositions; define recommendation validation separately from causal proof. |

## Other material gaps

| Priority | Original section | Gap | Correction in v1.1 |
|---|---|---|---|
| High | 5.2, 8.5, 15 | Redaction is described mainly for logs. Metadata, artifact names, XML attributes, diff text, tool results, and exception logging can also contain secrets. Archive and XML parsing limits are unspecified. | Extend redaction to every ingress and egress path, quarantine failures, bound decompression and size, reject archive traversal, and disable XML external entities. |
| High | 13.6, 15.2 | Redaction does not make log-derived content safe to render: Markdown or HTML can still contain hostile markup and links. | Escape report text, disable raw HTML, and validate generated links on all delivery surfaces. |
| High | 15.1, 13.2 | “Check repository access” does not define identity binding, role permissions for mutations, or revocation/cache behavior. A GitHub App installation gives service access, not each user access. | Bind stable GitHub identity, specify reader/maintainer/admin roles, revalidate private access, and fail closed on revocation. |
| High | 14.2, 15.4 | Reviewing model-provider terms is too weak as a transfer control for private source and logs; deletion semantics for model context and backups are absent. | Default private model processing off, require tenant-admin policy, enforce it in the gateway, and specify provider/backup/deletion limits. |
| Medium | 16 | A PostgreSQL queue plus a transactional outbox may duplicate scheduling infrastructure when the queue can join the domain transaction. “Every side effect is idempotent” conflicts with the stated unknown model outcomes. | Test transactional enqueue in P0; use an outbox only if needed. Scope idempotency to repeatable internal effects and cap unknown provider cost. ADR-024 needs confirmation. |
| Medium | 8.10, 15.3 | The regression window assumes a complete commit comparison and accessible tested SHA. Synthetic PR merge refs, custom checkout, force-pushes, and truncated diffs can break that assumption. | Snapshot and verify the tested SHA, record compare completeness, and abstain from strong causal claims when ancestry or diff is incomplete. |
| Medium | 6.5, 9.3 | Cluster lineage is defined, but a published group's membership can also change after split, merge, or reprocessing. | Add group revisions and lineage; bind Diagnosis to its input snapshot. |
| Medium | 20, 22 | “Locked” ADR-024/025/028 conflict with the corrections above. The definition of done requires OIDC despite CLI/static delivery being the core product. | Mark ADR changes as proposed until checked against v1.4; make OIDC qualification conditional on enabling delivery. |
| Medium | 18 | The 77–117 day total adds implementation and annotation estimates while annotation is said to run in parallel. Gate work and integration delays are not included. | State implementation and annotation labor separately and avoid presenting the sum as elapsed delivery time. |

## Decisions to close before implementation

1. **Artifact contract:** Require a producer manifest for each JUnit artifact, including run ID, attempt, job key/matrix identity, and digest. Exercise a two-attempt matrix fixture.
2. **Checkout identity:** Define the trusted source for the exact tested SHA. When it is not verified, skip ancestry-based baseline selection.
3. **Queue transaction:** Prove whether domain write and enqueue can commit atomically with the chosen library; use an outbox only if the proof fails.
4. **Private model data:** Record tenant opt-in, provider terms, retention, region, and deletion behavior before sending private evidence.
5. **Release protocol:** Freeze cost, latency, abstention, claim-review, and redaction criteria before opening the held-out set.
6. **Architecture baseline:** Confirm changes to ADR-024, ADR-025, and ADR-028 against the owning TraceRoot v1.4 record.

## GitHub documentation checked

- [Workflow jobs REST API](https://docs.github.com/en/rest/actions/workflow-jobs): separate run-attempt job listing; generic run listing defaults to the latest execution.
- [Artifacts REST API](https://docs.github.com/en/rest/actions/artifacts): artifact listing is by repository or workflow run, which motivates explicit attempt and producer attribution.
- [OIDC reference](https://docs.github.com/en/actions/reference/security/oidc): OIDC `run_id`, `run_attempt`, `workflow_ref`, `workflow_sha`, and numeric repository claims describe the workflow that minted the token.
- [Workflow events](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows): `workflow_run` trigger behavior and elevated downstream permissions.
- [Secure use reference](https://docs.github.com/en/actions/reference/security/secure-use): handling untrusted content in privileged workflows.
