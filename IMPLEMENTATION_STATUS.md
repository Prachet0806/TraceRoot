# TraceRoot implementation status

**Updated:** 2 December 2026
**Target:** [v1.2 plan](TraceRoot-Engineering-Plan-v1.2.md)  
**Pilot state:** Locally runnable Python/SQLite path; Docker Compose configuration
binds the API to host loopback. The isolated Docker smoke test passed image build,
health, cited report, restart and backup restore. Local fixture tests cover
the implemented paths, not every v1.2 acceptance proof. Live GitHub App,
OIDC JWKS, hosted isolation, restore and held-out evaluation remain open.

| Area | Current code | Remaining for live/hosted qualification |
|---|---|---|
| GitHub collection | Attempt-specific jobs, bounded log download, webhook HMAC, registered repository and workflow allowlists, durable local work queue, App JWT and installation-token rotation, page-based reconciliation (`reconcile_repository`), rate-limit backoff (`RateLimitError`), installation revocation handling, and run/job metadata | Live GitHub App installation and production webhook traffic |
| Evidence | Extended pattern redaction (`patterns-2`), canonical text/hash, `evidence_span`, `LocalEvidenceStore` object storage abstraction, OIDC job-authenticated submission (`submit_job_evidence`), XXE-safe bounded JUnit XML parser (`parse_junit_xml`), unified `get_test_outcomes` read contract, checkout attestation (`INSTRUMENTED_CHECKOUT`/`JOB_REPORTED`/`UNKNOWN`), tombstone and full derivative/snapshot invalidation | Live GitHub OIDC JWKS signature fixture and hosted object storage |
| Diagnosis | Python/pytest observations, within-job fingerprints, `RunAnalysis` monotonic stage/wait/outcome state machine, `CorrelatedGroup` split lineage, immutable `AnalysisSnapshot` and revision publication, Publication Rule v0 claim-verification engine (`verify_claims`, confound/alternative enumeration, lineage-root independence) | Counterexample corpus review before enabling `STRONGLY_SUPPORTED` |
| Comparison | Conservative push/same-branch `decide_baseline`, `evaluate_domain_comparison` (separating declared vs installed dependencies), GitHub `compare_commits` ancestry client, `run_baseline_comparison` persistence and diagnosis integration | Labelled PR/cross-branch corpus before expanding beyond push/same-branch |
| API | Signed webhook endpoint, OIDC `POST /api/v1/job-evidence`, bearer-token user auth, `READER`/`MAINTAINER`/`TENANT_ADMIN` RBAC with tenant-neutral 404s, cursor pagination, idempotency keys, and minimal API routes in `traceroot/server.py`. Revocation removes roles and hides reports; idempotency replay is bound to the same attempt. | External OAuth/GitHub user session exchange and TLS reverse proxy deployment |
| Knowledge and AI | `Issue` and `IssueClusterMapping` (`CANDIDATE`/`CONFIRMED`/`REJECTED`) review workflow; bounded `ModelGateway` (`invoke_bounded_model`) with tenant opt-in gate, redaction, read-only tool allowlist, and budget reservation/settlement | Live LLM provider configuration and paired evaluation gate |
| Delivery | CLI, HTTP API, fixture workflow, and local Compose configuration with persistent SQLite and an optional GitHub worker. Isolated container smoke passes build, health, report, restart and SQLite restore. CLI tokens are generated rather than supplied on a command line. | Hosted deployment, alerting, retention-aware backup and restore drill |
| Evaluation | Three deterministic incident-family fixtures now execute without skipped tests; the harness reports `exploratory_only`. | Labelled development and held-out incident corpus, pre-registered thresholds, user study, and paired release gate |

The [pilot runbook](docs/LOCAL_PILOT.md) gives local commands and the supported
Phase 1 workflow. The [Phase 2 plan](docs/PHASE2_LIVE_COLLECTION_PLAN.md)
defines the next live proof. PostgreSQL migration helpers exist, but
application queries use SQLite; the local Compose stack therefore uses SQLite.
