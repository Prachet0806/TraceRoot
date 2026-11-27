# 08 — Implementation sequence and acceptance

**Status:** Delivery sequence specified. A local fixture-driven P0 prototype now exists; no live GitHub integration or deployment environment has been qualified.

## Start with a thin result

The first demonstrable result is one failed job and one successful job from a controlled GitHub repository, collected under distinct attempt IDs, with redacted cited failure observations and a deterministic report. It may say `NO_ELIGIBLE_BASELINE` or `TEST_REPORT_UNATTRIBUTED`. That is a useful and honest result. Build only the tables, commands and API routes needed for this slice; keep later module boundaries as interfaces rather than nine independently completed subsystems.

| Milestone | Work | Acceptance |
|---|---|---|
| M0: contracts and fixture repository | Freeze P0 identity/state/security invariants, supported workflow shape and first 10–15 engineering fixtures | Exact expected outcomes for reruns, duplicate delivery, missing logs, hostile input, and private read denial |
| M1: collection and evidence | GitHub App/webhook, attempt-specific jobs, durable command skeleton, redaction, log/annotation storage | Real run and rerun collected; no cross-attempt contamination; crash/retry converges |
| M2: deterministic diagnosis | Python/pytest-log parser, conservative grouping, sealed snapshot, CLI/JSON/Markdown report | Every factual claim resolves to canonical redacted evidence; unsupported parser cases abstain |
| M3: optional JUnit path | Live job-authenticated direct submission experiment and test-outcome read model | OIDC claim/job mapping and adversarial matrix/rerun cases pass; otherwise feature remains disabled |
| M4: baseline P1 | Push/same-branch candidate chain, environment/source deltas, same-SHA path | Labelled eligibility corpus; unknown ancestry abstains; no false lockfile-as-installed claim |
| M5: measured expansion | Regression window, cross-job correlation, Issue recurrence, AI one at a time | Each addition improves a pre-registered outcome at acceptable cost and safety |
| M6: release qualification | Authorization/RLS, deletion, provider policy, fault injection, evaluation | [Evaluation](07-evaluation.md) external-release gate passes |

Run a small user study after M2: ask developers to locate the failing step and explain what the report did and did not establish. Use observed confusion and time-to-answer to revise the report before building agent investigation.

## Critical path and estimates

The v1.1 estimate of 62–92 implementation days plus 25–40 annotation days is a lower-bound labor forecast for its larger scope, not a delivery date for this sequence. M0–M4 have unresolved GitHub integration and corpus risks, so assign time ranges only after the fixture repository and live OIDC/checkout experiments. Track planned versus actual effort by milestone, including rework, security qualification, evaluation and deployment. Annotation begins with M0 and runs alongside engineering; it is not added blindly to calendar duration.

## Dependency rules

- M1 needs the Pipeline and Evidence P0 contracts, but not Issue, memory or model tables.
- M2 needs a sealed AnalysisSnapshot and minimal API, but not a complete causal verifier; it can publish observations and explicit uncertainty.
- M3 must not turn on test-level history if authenticated job mapping fails. The product continues with log-based reports.
- M4 must not turn on ancestry-based baselines for PR merge executions until a separate policy and fixtures exist.
- M5's AI layer is contingent on a deterministic comparator that already demonstrates value. Provider policy and budget recovery must pass before private content is sent.
- Optional GitHub summary delivery and dashboard are separate decisions after the core report is useful.

## Deployment proof

Before external users, prove installation/revocation, webhook replay, GitHub rate-limit recovery, object storage expiry/deletion, backup deletion policy, tenant isolation, report rendering, model opt-in, operational alerting and restore from backup in the intended environment. Local fixture success is not hosted or production qualification.
