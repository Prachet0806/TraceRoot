# 04 — Baseline and comparison contract

**Status:** P1 push/same-branch policy specified for a pilot. PR merge-run and cross-branch policies are blocked on labelled fixtures; v1.1's universal strict-ancestry rule is not valid for all PR merge executions.

## Versioned result chain

```text
CandidateSet → EligibilityResult → ShortlistRank → EvidenceRequest
             → ComparabilityResult → BaselineDecision → ComparisonResult
```

Each record carries `algorithm_version`, failed job ID, candidate job ID when applicable, input IDs/hashes, decision time, status, reason codes and deterministic tie-break fields. A new algorithm version or new evidence creates new records. The Diagnosis snapshot references one immutable `BaselineDecision`, including `NO_ELIGIBLE_BASELINE` or `NO_COMPARABLE_BASELINE`.

## Pilot eligibility policy

For P1, an eligible conventional baseline has the same numeric repository ID, workflow ID, `push` event, exact branch ref, normalized job identity and matrix-axis values, completed successful **job** outcome, and a distinct candidate attempt. Both jobs have `INSTRUMENTED_CHECKOUT` under the supported workflow contract. The candidate checked-out commit must be a strict ancestor of the failed checked-out commit according to a complete GitHub compare/ancestry result. A job's parent workflow may have failed for another job; that does not automatically invalidate this job as a baseline. Skipped/cancelled/neutral jobs are not successes.

The policy table is explicit:

| Failing context | Candidate | P1 decision |
|---|---|---|
| Push on branch X | Push on X, strict verified ancestor | Eligible if all job/matrix gates pass |
| Push on X | Push on another branch or default branch | `INELIGIBLE_BRANCH_CONTEXT` |
| PR merge execution | Any candidate | `UNSUPPORTED_EVENT_CONTEXT` until PR-specific fixtures establish a safe policy |
| Schedule/manual/merge queue | Any candidate | `UNSUPPORTED_EVENT_CONTEXT` until separately specified |
| Same verified checked-out SHA | Any event-compatible job | `SAME_SHA_COMPARISON`, never a regression baseline |
| Unknown or job-reported checkout SHA | Any | `ANCESTRY_UNKNOWN` |
| Ahead/diverged/incomplete compare result | Any | `INELIGIBLE_ANCESTRY` or `ANCESTRY_UNKNOWN` |

This narrow table is an MVP limitation, not a claim that other contexts are intrinsically incomparable. PR merge commits can be non-ancestral even when the PR head advances; a future policy must consider head and base lineage and actual tested merge trees without substituting one for another.

## Deterministic selection algorithm

1. **Retrieve:** list bounded historical jobs from the same repository/workflow, newest first, with a fixed lookback window and pagination ceiling. Persist retrieval completeness. An incomplete result set may still support a candidate but is flagged as `HISTORY_PARTIAL`.
2. **Gate:** emit one `EligibilityResult` per candidate with all gate outcomes, not only the first failure. Unknown is not pass. Ancestry API failure is `ANCESTRY_UNKNOWN` and makes that candidate ineligible for conventional selection.
3. **Shortlist:** among eligible candidates, order by commit distance (`behind_by` ascending), completion time descending, and numeric GitHub job ID ascending. Fetch Tier 1 for the first five. This ranking uses only Tier 0 fields; it never inserts missing environment/test values as neutral scores.
4. **Compare:** for each shortlisted pair, classify runtime, declared dependencies, installed dependencies, runner, actions, services, workflow config and test outcomes as `MATCH`, `DIFFERENT`, `UNKNOWN`, or `INCOMPARABLE`, each with source evidence IDs and observation method. Lockfile equality is only declaration equality. Use the unified test-outcome read contract.
5. **Profile:** select a deterministic required-domain profile from the failure mechanism: `IMPORT_OR_INSTALL` requires runtime, installed/declared dependency distinction and source context; `TEST_ASSERTION` requires source and test identity/outcome; `WORKFLOW_STEP` requires workflow/action/runner; `UNKNOWN_MECHANISM` reports all domains with no causal-strength upgrade. A domain is observed only when both sides have comparable evidence. Profile and version are persisted.
6. **Decide:** choose the eligible candidate with the greatest count of observed required domains; then the nearest ancestor; then most recent completion; then lowest job ID. If no candidate has any observed required domain, return `NO_COMPARABLE_BASELINE`. If none is eligible, return `NO_ELIGIBLE_BASELINE`. A selected candidate with missing required domains is `LIMITED_COMPARABILITY`; all required domains observed is `FULL_COMPARABILITY`. Persist every missing domain and alternative candidate's reason.

The count is a transparent initial ranking rule, not a measure of diagnostic certainty. A future weighted score requires labelled development cases and an algorithm-version change. No universal 0.50 threshold gates selection. Claim verification uses the **specific domains required by a claim**; a selected baseline does not authorize a causal statement by itself.

## Regression and same-SHA paths

Same-SHA comparisons report outcome instability and observed environment/test differences. They do not create a conventional source-change window. A passing rerun is evidence of intermittency, not proof that the initial failure was harmless. A regression window records last comparable success, first observed failure, intermediate attempts, missing history, non-monotonic sequences and diff completeness. Truncated or unavailable diffs cap causal strength and remain explicit in reports.

## Acceptance cases

- A nearer candidate has missing install evidence and a farther candidate has it: the required-domain rule chooses deterministically and records the proximity tradeoff.
- A candidate has a matching lockfile but no installed-package evidence: dependency installation comparison is `UNKNOWN`, never `MATCH`.
- PR head advances while the merge ref changes: P1 returns `UNSUPPORTED_EVENT_CONTEXT`, not a false ancestry result.
- Two jobs have the same name but different matrix axes: eligibility rejects the mismatch.
- GitHub compare fails after a timestamp prefilter: candidate is `ANCESTRY_UNKNOWN` and excluded.
- The selected baseline changes after publication: create a new BaselineDecision, AnalysisSnapshot and Diagnosis revision.

**Open proof:** build a labelled baseline corpus including push, PR merge, same-SHA, changed base, divergent branch, manual/scheduled, matrix rename and incomplete GitHub API responses before expanding the eligibility table.
