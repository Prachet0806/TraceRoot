# TraceRoot design issue register

**Date:** 27 November 2026  
**Source:** Historical review of the superseded v1.1 plan; open proof and decisions are maintained here.
**Status key:** `SPECIFIED_UNTESTED` = contract and acceptance case written, no implementation proof; `LOCAL_PROTOTYPE` = part of the behavior passes local fixture tests but live proof remains; `LIVE_PROOF_OPEN` = GitHub/provider experiment required; `DEFERRED` = outside current slice; `DECISION_OPEN` = owning ADR or threshold not confirmed. No row is marked closed merely because prose was added.

This register preserves the 27 November design-review status. For current
implementation and local verification, use the
[implementation status](../IMPLEMENTATION_STATUS.md).

Section numbers identify the original requirement. “Acceptance” is the proof required to close the issue; a linked specification is not itself that proof.

## Architectural correctness and P0 blockers

| ID | Original requirement → defect | Correction and exact contract | Acceptance | Status / remaining uncertainty |
|---|---|---|---|---|
| TR-01 | §9.1 monotonic run state → COMPARING/wait/return loop | [Pipeline: state model](02-pipeline.md#state-model) separates stage, wait and terminal outcome on `RunAnalysis` | Crash/retry and late-evidence cases preserve old revision | `SPECIFIED_UNTESTED`; DB/worker implementation open |
| TR-02 | §6.8, §9.3 append-only Diagnosis → referenced inputs can drift | [Domain: AnalysisSnapshot](01-domain-database.md#analysissnapshot) seals typed evidence, group, baseline, comparison, completeness and claim references | Change baseline, split group, delete evidence; old snapshot remains historically identifiable and current validity changes | `SPECIFIED_UNTESTED`; physical SQL/transaction design open |
| TR-03 | §12.5 strong causal rule → one change plus plausible link may still be coincidence | [Diagnosis: publication rule](05-diagnosis.md#publication-rule-version-0) separates temporal, mechanism, discriminator and intervention | Negative counterexamples return `INCONCLUSIVE` or limited support; strong gate stays off | `DECISION_OPEN`; ADR-028 and future discriminator rule need review |
| TR-04 | §6.2–6.3 artifact manifest → run/attempt/job producer is not proved | [Evidence: job-authenticated submission](03-evidence.md#test-report-origin-job-authenticated-submission) replaces manifest-only attribution; artifact fallback stays run-associated | Two attempts, matrix legs, forged cross-job submission/receipt and OIDC/API mismatch fixtures | `LIVE_PROOF_OPEN`; OIDC claim↔job mapping and deployment behavior untested |
| TR-05 | §6.2, §10 checked-out SHA → event or reported SHA may differ from tested checkout | [Evidence: checkout identity](03-evidence.md#checkout-identity) defines qualified attestation states; [Comparison](04-comparison.md#pilot-eligibility-policy) abstains otherwise | Custom checkout and PR merge fixtures do not select ancestry baseline | `LIVE_PROOF_OPEN`; supported workflow instrumentation not tested |
| TR-06 | §6.5, §9.3 cluster lineage → published group membership can change | [Domain: Group and Issue transitions](01-domain-database.md#group-and-issue-transitions) requires group revisions and successors | A/B/C split preserves old Diagnosis and creates candidate Issue links | `SPECIFIED_UNTESTED`; SQL lineage constraints open |
| TR-07 | §5.6, §12.7 `PARTIAL` mixes group and run disposition | [Domain](01-domain-database.md#identity-and-ownership) and [Diagnosis](05-diagnosis.md#claim-types-and-evidence-roles) keep publication scope explicit | Mixed group outcomes yield partial run report, no partial group Diagnosis | `SPECIFIED_UNTESTED`; response tests open |

## Security boundaries

| ID | Original requirement → defect | Correction and exact contract | Acceptance | Status / remaining uncertainty |
|---|---|---|---|---|
| TR-08 | §13.6 OIDC delivery run → source run not token-bound | [API/security: optional delivery](06-api-security.md#optional-github-summary-delivery) defers feature and forbids source-run-specific authorization claim | Fork-controlled workflow cannot obtain a broader report; source binding tested before any such claim | `DEFERRED`; ADR-025 and binding protocol open |
| TR-09 | §8.5 redaction mainly text logs → metadata/XML/archive/tool paths leak or exhaust resources | [Evidence: states and provenance](03-evidence.md#evidence-states-and-provenance) and [threat model](06-api-security.md#assets-and-trust-boundaries) | Secret and hostile archive/XML corpus quarantines correctly | `SPECIFIED_UNTESTED`; redactor and parser fixtures open |
| TR-10 | §15.2 redacted report text → hostile Markdown/HTML remains active | [API/security: threat model](06-api-security.md#assets-and-trust-boundaries) requires inert rendering and safe links | Script and link payload render as text in CLI/Markdown/HTML | `SPECIFIED_UNTESTED`; renderer choice open |
| TR-11 | §15.1 installation access → user access and mutation roles undefined | [API/security: roles](06-api-security.md#roles) binds stable GitHub ID and per-action role | Foreign opaque ID returns neutral 404; revocation invalidates cache | `SPECIFIED_UNTESTED`; auth provider/RLS integration open |
| TR-12 | §14.2, §15.4 private evidence → provider transfer/deletion limits unclear | [Evidence: deletion/model transfer](03-evidence.md#deletion-and-model-transfer) and [security gate](06-api-security.md#security-release-gate) | Opt-out blocks all model paths, including retries/tools; deletion invalidates derivatives | `DECISION_OPEN`; provider terms, retention SLA and deployment selection open |

## Evaluation validity and comparison

| ID | Original requirement → defect | Correction and exact contract | Acceptance | Status / remaining uncertainty |
|---|---|---|---|---|
| TR-13 | §10.1–10.3 score used unavailable Tier 1 fields; event/branch rules vague | [Comparison: versioned result chain and algorithm](04-comparison.md#deterministic-selection-algorithm) uses Tier 0 shortlist, explicit push policy and per-domain comparability | Labelled candidate corpus covers unknown ancestry, matrix mismatch and missing installed deps | `SPECIFIED_UNTESTED`; PR/cross-branch policy deferred |
| TR-14 | §6.3 success-set compression → two test-history representations leak to callers | [Domain: unified test-outcome read](01-domain-database.md#unified-test-outcome-read-contract) hides physical storage and preserves UNKNOWN | Truncated report never converts absent test to pass/skip | `SPECIFIED_UNTESTED`; actual parser capability matrix open |
| TR-15 | §2.1, §6.4 “pyproject lockfile” → declaration and installed state confused | [Comparison](04-comparison.md#deterministic-selection-algorithm) distinguishes declared/installed values and retains provenance | Matching `pyproject.toml` with no install report yields installed state UNKNOWN | `SPECIFIED_UNTESTED`; exact package-file allowlist open |
| TR-16 | §17 small ambiguous cohort and correlated trials → overconfident gate | [Evaluation: corpus, procedure and gates](07-evaluation.md#corpus-and-labels) uses incident families, paired counts and frozen protocol | Four-arm benchmark and held-out results meet the published accuracy, evidence, abstention, cost, and latency gates | `SPECIFIED_UNTESTED`; corpus, benchmark runners, and results pending |
| TR-17 | §8.10 regression window → incomplete diff and PR merge ancestry misread | [Comparison: pilot policy](04-comparison.md#pilot-eligibility-policy) limits P1 to push/same branch and records missing context | PR merge with advancing head cannot pass universal strict-merge-SHA ancestry gate | `SPECIFIED_UNTESTED`; PR policy requires separate experiment |

## Implementation and planning

| ID | Original requirement → defect | Correction and exact contract | Acceptance | Status / remaining uncertainty |
|---|---|---|---|---|
| TR-18 | §16 queue + outbox and “all effects idempotent” → unnecessary dual path and impossible provider guarantee | [Pipeline: transaction boundaries](02-pipeline.md#transaction-boundaries) chooses atomic enqueue or outbox after experiment | Kill-at-boundary suite yields one logical publication and bounded provider cost | `LIVE_PROOF_OPEN`; queue library and ADR-024 open |
| TR-19 | §18, §23 late orchestration/CLI/security → prerequisites appear after dependents | [Implementation: milestones](08-implementation.md#start-with-evaluation) puts the labelled benchmark first and uses the evidence path for collection | M0 development benchmark and M2 real repository report with cited observations and abstention | `LOCAL_PROTOTYPE`; benchmark and live collection pending |
| TR-20 | §18 labor sum → presented as delivery forecast despite parallel annotation and omitted integration | [Implementation: critical path](08-implementation.md#critical-path-and-estimates) treats estimate as lower bound | Milestone forecast records actual integration/security/evaluation time | `DECISION_OPEN`; fixture and deployment effort unknown |
| TR-21 | §20, §22 locked ADRs and optional OIDC criterion → authority conflict | [v1.2: authority](../TraceRoot-Engineering-Plan-v1.2.md#authority-and-unresolved-baseline) keeps changes provisional | Compare actual v1.4 ADR source; record accepted/rejected amendments | `DECISION_OPEN`; v1.4 source not in workspace |
| TR-22 | v1.1 broad MVP → value test buried under architecture | [v1.2: product hypothesis and slices](../TraceRoot-Engineering-Plan-v1.2.md#product-hypothesis) puts evaluation first and defers issue recurrence, model investigation, and UI expansion | Four-arm development benchmark, P1 passing-run ablation gate, and M2 user study | `SPECIFIED_UNTESTED`; buyer/user value unmeasured |
| TR-23 | v1.1 route catalogue → request/response, async and error semantics incomplete | [API/security: minimal API](06-api-security.md#minimal-api) defines P0/P1 routes and resource/error states | Contract tests for idempotency, cursor, 202 polling, abstention vs error | `SPECIFIED_UNTESTED`; full OpenAPI and auth integration open |

## P0 closure rule

TR-01/02/03/04/05 plus TR-09/11 are the blocking design subjects in the critical review. Their contracts now specify behavior and negative cases, but **none is implementation-closed**. P0 metadata/log/report work may start under the explicit feature limits in [v1.2](../TraceRoot-Engineering-Plan-v1.2.md). Enable JUnit history only after TR-04 live proof; ancestry baseline only after TR-05 live proof; strong causal claims only after TR-03 rule review. External release also requires the security and evaluation gates.
