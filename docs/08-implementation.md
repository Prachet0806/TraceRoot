# 08 — Implementation sequence and acceptance

**Status:** Delivery sequence specified. The local Docker smoke passed; live
GitHub integration and hosted deployment are not qualified. See the
[current status](../IMPLEMENTATION_STATUS.md).

## Start with evaluation

The first deliverable is the dataset manifest, label rubric, frozen split and runnable four-arm benchmark in the [evaluation protocol](07-evaluation.md). Run the development scorecard before expanding diagnosis scope. Use the local evidence path for corpus work and run a controlled GitHub pilot alongside collection.

The first live evidence result is one failed job and one successful job from a controlled GitHub repository, collected under distinct attempt IDs, with redacted cited failure observations and a deterministic report. It may say `NO_ELIGIBLE_BASELINE` or `TEST_REPORT_UNATTRIBUTED`. That is a useful and honest result. Build only the tables, commands and API routes needed for this slice; keep later module boundaries as interfaces rather than nine independently completed subsystems.

| Milestone | Work | Acceptance |
|---|---|---|
| M0: evaluation and engineering fixtures | Collect and label 150–300 real failed runs. Version the dataset and build all four evaluation arms. Freeze the P0 identity, state, and security invariants and retain separate engineering fixtures. | E0 passes with a paired development scorecard. Engineering fixtures define expected outcomes for replay, missing logs, hostile input, and unauthorized access. |
| M1: collection and evidence | GitHub App/webhook, attempt-specific jobs, durable command skeleton, redaction, log/annotation storage | Real run and rerun collected; no cross-attempt contamination; crash/retry converges |
| M2: deterministic diagnosis | Python/pytest-log parser, conservative grouping, sealed snapshot, CLI/JSON/Markdown report | Every factual claim resolves to canonical redacted evidence; unsupported parser cases abstain |
| M3: optional JUnit path | Live job-authenticated direct submission experiment and test-outcome read model | OIDC claim/job mapping and adversarial matrix/rerun cases pass; otherwise feature remains disabled |
| M4: baseline P1 | Push/same-branch candidate chain, environment/source deltas, same-SHA path, and claim-to-evidence links | Eligibility and citation fixtures pass. Compare full TraceRoot with its passing-run ablation on development data, then apply the P1 gate at release qualification. |
| M5: measured expansion | Regression window, cross-job correlation, issue recurrence, or bounded model reasoning one at a time | Each addition earns its place on development data and meets cost and safety limits before it enters the release candidate. |
| M6: release qualification | Authorization/RLS, deletion, provider policy, fault injection, evaluation | [Evaluation](07-evaluation.md) gates pass for external comparative RCA |

After M2, ask pilot users to locate the failing step and explain what the report establishes. Record report counts, maintainer usefulness, and time to answer. Use that feedback to revise the report before expanding it. Automated fixes, draft fix PRs, and validation reruns for fixes stay outside this release.

## Critical path and estimates

Estimate effort by milestone after the fixture repository and live OIDC/checkout experiments. Track integration, rework, security qualification, evaluation and deployment separately from annotation; do not present labor estimates as calendar duration.

## Dependency rules

- M0 is the critical path. M1 can support corpus collection in parallel using the Pipeline and Evidence P0 contracts.
- M2 needs a sealed AnalysisSnapshot and minimal API, but not a complete causal verifier; it can publish observations and explicit uncertainty.
- M3 must not turn on test-level history if authenticated job mapping fails. The product continues with log-based reports.
- M4 must not turn on ancestry-based baselines for PR merge executions until a separate policy and fixtures exist.
- M5's AI layer is contingent on a deterministic comparator that already demonstrates value. Provider policy and budget recovery must pass before private content is sent.
- Optional GitHub summary delivery and dashboard are separate decisions after the core report is useful.

## Deployment proof

Before external users, prove installation/revocation, webhook replay, GitHub rate-limit recovery, object storage expiry/deletion, backup deletion policy, tenant isolation, report rendering, model opt-in, operational alerting and restore from backup in the intended environment. Local fixture success is not hosted or production qualification.
