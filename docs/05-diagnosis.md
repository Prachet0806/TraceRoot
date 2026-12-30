# 05 — Diagnosis and claim-verification contract

**Status:** P0 factual/deterministic publication specified. Causal strength above `SUPPORTED_WITH_LIMITATIONS` remains disabled until a versioned rule and counterexample corpus pass review.

## Claim types and evidence roles

A claim is `OBSERVATIONAL`, `DESCRIPTIVE`, `COMPARATIVE`, `CAUSAL`, or `RECOMMENDATION`. Its evidence links carry `SUPPORTS`, `CONTRADICTS`, `CONFOUNDS`, `CONTEXTUAL`, or `DERIVED_FROM`, plus exact evidence version/span and lineage root. A recommendation has `PROPOSED`, `VALIDATED`, or `REJECTED` action status. `VALIDATED` means a recorded, versioned check established that the recommendation is applicable to the described context; it does not mean the action was performed, fixed the failure, or raised causal strength.

For causal reasoning, label the role of each evidence item separately:

| Role | Establishes | Does not establish |
|---|---|---|
| Temporal association | Change and failure fall in a candidate interval | Cause |
| Mechanistic compatibility | A versioned linker connects change to failing path/step | That the link was exercised or decisive |
| Discriminator | A contrast favors one hypothesis over named alternatives | Independence by itself |
| Independent corroboration | A separately produced source supports the same fact | Causal identification by itself |
| Intervention | An isolated change to a suspected factor changes the observed outcome under controlled conditions | Universal applicability outside tested conditions |

Lineage is a graph, not a count of citations. Record the raw capture/producer, execution ID, transformation parents, parser version and any shared underlying event. A log span, parsed traceback and model summary derived from that span are **one** lineage. A JUnit report and log from the same job may independently confirm a test name, but do not independently establish the cause of that job's failure. The verifier cannot use two descendants of one lineage as two corroborating causal observations.

## Publication rule, version 0

| Output | Required evidence | Blocking conditions |
|---|---|---|
| Factual observation | Direct attributable redacted span or typed field | Missing/expired source, parser uncertainty not disclosed |
| Comparative fact | Eligible baseline decision and observed values on both sides with provenance | Unknown/incomparable side, unverified job attribution |
| Immediate failure mechanism (`FAILED_STEP`) | A versioned rule identifies the failed check and its immediate mechanism in canonical log spans. Primary failed jobs must agree on the mechanism. A status job may be treated as a relay if its log names failed required jobs that match diagnosed job identities. | Missing or contradictory terminal context, unexplained jobs, or competing mechanisms. An HTTP error or a generic nonzero exit alone is insufficient. |
| `INCONCLUSIVE` causal result | Failure observed but cause cannot be separated | This is the default when required causal inputs are absent |
| `SUPPORTED_WITH_LIMITATIONS` change attribution | Temporal precedence, confirmed direct mechanistic link, no decisive contradiction, explicit alternatives/confounds, and relevant domain evidence from both contexts | Link inferred only by model/path name, unknown checkout/ancestry, decisive alternative, unobserved critical domain |
| `STRONGLY_SUPPORTED` | All supported conditions **plus** a versioned, independently produced contrast or intervention that distinguishes the leading cause from material alternatives; no unresolved material confound or critical missing domain | Mere single change, narrow window, stack frame, passing rerun, duplicate evidence lineage or undocumented discriminator |
| `REPRODUCED` | Controlled reproduction or intervention with its own protocol, environment and result evidence | Unavailable in MVP unless external qualified evidence is reviewed under a later rule |

An immediate mechanism can receive `SUPPORTED_WITH_LIMITATIONS` from the failed job's evidence. It leaves attribution to a triggering change or underlying systemic cause open. The passing-run eligibility and comparison requirements continue to apply to change attribution.

For the initial release, the verifier may publish factual and comparative claims and `INCONCLUSIVE` or `SUPPORTED_WITH_LIMITATIONS` causal language. `STRONGLY_SUPPORTED` is feature-gated off until a rule-version review defines allowed discriminator classes with positive and negative fixtures. A model score never changes the result. Do not rewrite `SUPPORTED_WITH_LIMITATIONS` as “caused” in report prose.

TraceRoot can link a runner step, an actionable diagnostic, and a nonzero exit or failed-action marker in the same step. It cites those three log locations. A generic timeout, error code, or conflicting diagnostics do not establish an immediate mechanism. Existing format recognizers provide coverage where logs lack the generic runner markers. A message the step carried on after is not linked to the failure.

General tool rules (`traceroot/tool_errors.py`) read the failed step's own output for type-check and lint errors, failed pre-commit hooks, failing tests, coverage below its minimum, uncaught exceptions, Git, download or network failures, some build errors, and a check's own message when that message is its whole output. They stay silent if the command tolerates errors, unrecognized output follows the tool's report, or a step has more than three distinct errors or more than one explanation.

When terminal log markers are missing, TraceRoot can use a GitHub Actions step's recorded failure outcome. It cites the stored step record and the in-window diagnostic. Lines in the API's rounded boundary seconds or overlapping another step are excluded. Missing timings for active steps, multiple failed steps, and opaque or conflicting diagnostics leave the failure unresolved.

Passing-run claims cite both immutable, redacted job-input snapshots, linked to the failing and passing job IDs. The passing input records the ancestry used by the comparator. Missing domains stay unknown. A stored decision lacking an available citation on either side cannot publish a comparison claim.

## Confound and independence procedure

For each causal candidate, enumerate all observed co-changes in the comparison interval and mark `RELEVANT`, `EXCLUDED(rule_id,evidence)`, or `UNKNOWN`. Missing change history is `UNKNOWN`, never an empty list. A confound may be excluded only through an explicit rule with direct evidence; absence from a traceback is not an exclusion rule. Record alternative hypotheses even if the model is unavailable, using deterministic categories such as source, dependency, runner, workflow, external service and flaky/intermittent behavior. The verifier must name a discriminator's target alternative and explain the observed contrast.

**Counterexample 1:** Dependency and runtime versions both change; the test fails once and passes on a same-SHA rerun. A stack trace names the dependency. This supports mechanistic compatibility and intermittency, but cannot separate dependency, runtime or transient service effects. Output `INCONCLUSIVE` with those alternatives; no strong causal label.

**Counterexample 2:** Only one source file changed between two runs, and the failing stack contains that file. The file-path link is relevant but does not show that the changed lines executed or that environment drift did not matter. A comparative fact is allowed; causal strength remains `INCONCLUSIVE` unless direct mechanism and confound evidence satisfy the supported rule.

**Counterexample 3:** A parser emits a traceback and a model summary cites that traceback. The two citations share one lineage and cannot satisfy independent corroboration.

**Positive qualified case:** A maintainer supplies a documented revert/forward experiment on otherwise comparable runs, with the suspected dependency version as the controlled variable, exact install evidence and failure outcome. After independent review of confounds, a later rule version may permit `STRONGLY_SUPPORTED` or `REPRODUCED` according to the experiment's control quality. TraceRoot itself does not execute the experiment in MVP.

## Snapshot and revision rules

The verifier consumes a sealed [AnalysisSnapshot](01-domain-database.md), not live “latest” rows. It emits a rule-versioned decision record for every candidate claim: allowed/rejected, resulting strength, supporting/contradicting/confounding evidence IDs, and reason codes. Rejected claims remain in an internal audit record but never appear as published facts. A later baseline, evidence, group or rule change creates a new snapshot and Diagnosis revision. If cited evidence is deleted, current views show the dependent claim invalidated; the historical publication is not silently rewritten.

## Acceptance gate

Before enabling `STRONGLY_SUPPORTED`, reviewers must approve a counterexample set covering coincident single changes, multiple co-changes, log/JUnit shared lineage, same-SHA pass, missing runtime/dependency data, PR merge ancestry, truncated diff, generated code and externally supplied intervention. The verifier must return the expected lower strength on every negative fixture. Review every held-out strong claim manually; any unsupported strong claim fails the release gate and requires a new held-out cohort after the rule changes.
