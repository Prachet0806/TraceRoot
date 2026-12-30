# TraceRoot — engineering plan v1.2

**Date:** 27 November 2026

**Updated:** 8 December 2026

**Status:** Evaluation-first plan. Benchmark and live GitHub proof are pending.

**Design issues and proof:** [Issue register](docs/Issue-Register.md)

## Product hypothesis

For the same failed GitHub Actions execution, structured execution history and evidence comparison should let a developer identify the failure, identify relevant changes against a valid baseline, and reach a defensible explanation or abstention more reliably than analysis of the failed execution alone. The unit of value is an incident, not a model response.

The first release is organized around three observable outcomes:

1. **What failed:** job, step, test or exception, with a citation to redacted evidence.
2. **What changed:** a comparison against an eligible successful job, or an explicit reason no comparison is safe.
3. **What can be concluded:** an evidence-linked explanation with alternatives and limits, or abstention.

Do not promote a plausible model narrative to a diagnosis. Every later subsystem must demonstrate an incremental improvement against these outcomes.

## Release slices

Freeze the benchmark protocol and run the development comparison before expanding the diagnosis pipeline. Use the existing evidence path for corpus collection and a controlled live pilot. [Evaluation](docs/07-evaluation.md) defines the four benchmark arms and numeric release gates.

| Slice | Included | Exit evidence |
|---|---|---|
| E0: evaluation first | Label 150–300 real failed public GitHub Actions runs, split by incident family, and build the regex-only, last-200-lines LLM, TraceRoot, and passing-run ablation runners | Freeze the protocol and holdout. Publish a development scorecard before expanding diagnosis scope. |
| P0: evidence path | One installed repository and allowlisted workflow; completed run/attempt/job metadata; bounded redacted logs and annotations; Python traceback and pytest-log parsing; conservative within-job grouping; deterministic JSON/Markdown report; CLI retrieval; durable job skeleton | Real success and failure collected without cross-attempt mixing; all claims cite redacted spans; unknown inputs remain unknown; failure and retry fixtures pass |
| P1: comparison | Explicit baseline eligibility, verified or qualified checkout identity, per-job selection, selected environment/dependency fields, same-SHA path | Labelled eligible and ineligible cases, evidence-linked claims and abstention on unknown ancestry. Comparative RCA must pass the passing-run ablation gate. |
| P2: diagnostic value | Bounded regression-window analysis, additional parser fixtures, cross-job relation only if measured benefit | Paired evaluation shows useful gain and reports confident-but-wrong cases |
| P3: extensions | Issue recurrence, structured memory and bounded model investigation only after separate value and security gates | Incremental evaluation, policy and recovery qualification |
| Later | Dashboard, GitHub step-summary delivery, reproduction, other CI/language ecosystems | Separate decision record |

**Out of scope for this release:** automated fix generation, draft fix PRs, and reruns to validate proposed fixes.

P0 does **not** require a complete multi-tenant dashboard, issue lifecycle, repository memory, or AI agent. The service still enforces repository ownership, authentication, redaction, retention and deletion for the data it collects. A single-tenant pilot deployment may simplify tenant administration but cannot skip isolation checks in the API and data model.

JUnit history is conditional on the job-authenticated direct-submission protocol in [Evidence](docs/03-evidence.md). Until that protocol passes its live GitHub fixture, P0 uses logs and annotations and reports `TEST_REPORT_UNATTRIBUTED`. A repository-supplied manifest or artifact receipt alone cannot establish job-level report origin.

## Authority and unresolved baseline

The TraceRoot v1.4 architecture record was not present in this workspace. Changes proposed to ADR-024 (queue/outbox), ADR-025 (delivery), and ADR-028 (strong causal support) remain pending comparison with that record. If the record conflicts, resolve the conflict in an ADR before implementing the affected feature.

This overview controls release scope. The focused contracts below control implementation semantics for their subsystem. The issue register records unresolved decisions and required proof.

## Focused contracts

| Specification | Owns |
|---|---|
| [01 — Domain and database](docs/01-domain-database.md) | Identities, immutable analysis snapshots, group/issue semantics, test outcome read model |
| [02 — Pipeline](docs/02-pipeline.md) | State transitions, commands, transaction boundaries, recovery |
| [03 — Evidence](docs/03-evidence.md) | Provenance, artifact receipt, checkout identity, redaction and deletion |
| [04 — Comparison](docs/04-comparison.md) | Candidate eligibility, shortlisting, comparability, baseline decision |
| [05 — Diagnosis](docs/05-diagnosis.md) | Claim rules, evidence dependence, confounds and publication |
| [06 — API and security](docs/06-api-security.md) | Minimal routes, authorization, threat model, optional delivery |
| [07 — Evaluation](docs/07-evaluation.md) | Incident labels, paired experiments, release gates |
| [08 — Implementation](docs/08-implementation.md) | Slice order, acceptance and deployment work |

“Specified” means the contract identifies inputs, outputs, state and failure behavior. It does not mean a live GitHub, provider or deployment experiment has passed. The issue register records each open proof.

## Cross-cutting invariants

- Repository content, CI output, artifacts, test names and model results are untrusted data.
- Persist redacted canonical evidence; preserve source provenance, parser version and exact canonical hash.
- A run attempt is `(repository ID, GitHub run ID, attempt number)`. A job belongs to one attempt. A fingerprint is a matching attribute, not an identity.
- Published diagnoses bind to immutable input snapshots. Later evidence produces a new snapshot and revision; privacy deletion leaves a tombstone and invalidates derivatives.
- Unknown, missing, partial, incompatible and unauthorized are separate outcomes. None is converted to a match or a confident cause.
- The model has read-only bounded tools and proposes hypotheses. Application rules publish claims.
- A single coincident change, relevant stack frame or passing rerun does not prove causality.
- Private model processing is off until an authorized tenant policy enables it.
- A failed optional subsystem does not block the deterministic report unless it invalidates the report's cited facts.

## Immediate decisions

Start with the labelled dataset, benchmark runners, and development scorecard. Limit parallel implementation to evidence collection and the controlled live pilot. Before enabling JUnit attribution or ancestry-based baseline selection, complete the live fixtures listed in [Evidence](docs/03-evidence.md). Before publishing causal strength above `SUPPORTED_WITH_LIMITATIONS`, complete the counterexample corpus in [Diagnosis](docs/05-diagnosis.md). Before external release, complete [API and security](docs/06-api-security.md) and [Evaluation](docs/07-evaluation.md) gates.
