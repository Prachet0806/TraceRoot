# 07 — Evaluation protocol

**Status:** The corpus workflow and four-arm benchmark runners are implemented. The labeled real-run corpus, live provider results, and release evidence are pending. The existing three-family fixture harness remains an engineering smoke check.

## Question and unit

On the same GitHub Actions incidents, does TraceRoot improve top-1 root-cause accuracy and evidence quality over regex and an LLM given the log tail? Does eligible passing-run context add value beyond deterministic parsing, evidence selection, and claim checks? The independent unit is the incident family. Reruns, duplicate failures, multiple jobs, and repeated model trials stay within that family.

## Informal checks

These do not replace the labelled corpus and meet no gate below. Runs were public,
and each set's causes were locked (SHA-256 and time) before TraceRoot ran on it. One
labeller, the AI assistant that also wrote the rules, chose the causes and scored the
answers without blinding. After scoring, each set was used to improve the rules, so
only the first result on a set counts. The working files are in the git-ignored
`eval-work/` folder.

| Set (30 December 2026) | Build | Runs | Right | Partial | Wrong | No answer: missed | No answer: correct |
|---|---|---|---|---|---|---|---|
| `pilot30` | `e1b` | 31 | 3 | 1 | 0 | 24 | 3 |
| `fresh30` | `e2-tool-errors` | 26 | 4 | 3 | 2 | 15 | 2 |
| `fresh2` | `e4-more-tools` | 32 | 11 | 3 | 0 | 15 | 3 |

"Correct" means the log did not show the cause. Five of the 11 right answers on
`fresh2` are Dependabot runs, and one run repeats another's failure. The rules behind
the two wrong answers were narrowed afterwards, but no unseen run has tested that fix.
Redaction changed after `e4-more-tools` was scored.

## Corpus and labels

Collect **150–300 real failed GitHub Actions runs** from multiple public repositories, targeting 200 initially. Preserve attempt-specific job and step IDs, checked-out SHA when qualified, redacted log snapshots, and eligible historical runs where available. Record sampling criteria and excluded cases, including expired and incomplete logs. Keep unresolved and partial cases in the benchmark wherever the inputs support replay. Store redacted or redistributable evidence and retain provenance for each label.

Label each family with the failing job, step or test, adjudicated cause and acceptable equivalents, failure category, supporting log spans, disconfirming evidence or confounds, baseline eligibility, and missing evidence. Use categories for code regression, flaky test, infrastructure or network, configuration, other, and unresolved. Record the strength of the ground truth using confirmed fixes, repeated outcomes, expert adjudication, or unresolved. Reviewers may use later fixes to establish labels. Diagnosis variants receive only evidence available when the failure occurred. Two reviewers adjudicate disputed causes without seeing variant outputs. Unresolved incidents retain an explicit insufficient-evidence label.

Group by repository and recurring issue family, and use a later collection window for held-out cases where feasible. Keep related runs and near duplicates in one split. Target at least **60 independent held-out families**, including at least **30 adjudicated baseline-eligible families** and **15 unresolved families**. Eligibility comes from the frozen comparison policy and independent adjudication. Extend collection before opening the holdout if any minimum is missed. Report the naturally sampled cohort and any supplemental cases separately, including the share of cases eligible for comparison. Keep controlled engineering fixtures and the adversarial suite separate from the real-run benchmark.

## Variants and procedure

| Variant | Inputs and behavior |
|---|---|
| A — Regex only | Fixed, versioned rules scan the failed jobs' redacted logs and emit a ranked cause with source spans or abstain. No model or passing-run input. |
| B — Last-200-lines LLM | One fixed prompt receives the last 200 redacted log lines per incident from the failed jobs, combined in a documented deterministic order that preserves source IDs and line numbers. No parser-selected snippets, passing-run input, or tools. Freeze model, prompt, parameters, token cap, and price basis. |
| C — TraceRoot | The release candidate uses deterministic parsing, evidence selection, and claim checking, plus a qualified passing-run comparison and explicit deltas where eligible. It abstains from comparative attribution when comparison is unavailable. The initial benchmark uses the deterministic report path. |
| D — TraceRoot without passing-run context | Same version, parser, ranking, claim checks, configuration, and model policy as C. Disable passing-run discovery, comparison, and derived signals, including same-SHA passing outcomes. |

Give each arm the same incident snapshot, failed-run evidence, redaction policy, and output schema. Rank at most one cause for scoring, with its claim strength and citations, or emit an explicit abstention. Freeze runner versions and adjudication rules on the development split. Use three trials for stochastic arms, with incident-level mean scores and trial dispersion. Report paired wins, losses, ties, and 95% incident-family bootstrap intervals. Any optional model added to TraceRoot later gets a separate paired evaluation against deterministic TraceRoot.

## Step evidence and explanation ablation

Freeze the existing build and the revised source before public sampling. Replay the existing build, the revised attribution-only mode, and the revised attribution-plus-explanation mode on the same attempt snapshots. The attribution-only mode can use ordered action boundaries without changing the diagnostic vocabulary. The explanation mode can also report an explicit expected/observed mismatch and independently cited job mechanisms. The latter does not count as a ranked run diagnosis when jobs disagree.

Use the corpus and split requirements above. Record the decisive diagnostic spans, one-based step number and agreement on a run-level mechanism before replay. Measure step attribution and whether its output includes decisive lines separately from top-1 diagnosis. Preserve unresolved cases and audit every new diagnosis and every new abstention error. Use the eligible subset for passing-run lift. Report paired wins, losses, ties, and intervals, plus exact alias and semantic scores separately.

For a release decision, require at least a 5 percentage-point paired top-1 improvement over the frozen build with a 95% interval above zero, at least 95% claim support, and zero newly unsupported diagnoses on unresolved cases. A short or otherwise unqualified sample is exploratory.

## Metrics and failure classes

- **Top-1 root-cause accuracy** is the share of adjudicated families whose first cause matches the rubric. Abstentions and timeouts count as misses on these cases. Report localization and relevant-change identification separately.
- **Evidence support** is the share of published factual, comparative, and causal claims whose references resolve and substantively support the claim. A required citation that is missing counts as unsupported. Check resolvability automatically and have blinded reviewers assess support.
- **Coverage and abstention** report the share of all families receiving a diagnosis and the share of unresolved families correctly receiving insufficient evidence. **False confidence** is the share of all families with a strong root-cause assertion that reviewers find wrong or unsupported. Freeze how emitted confidence maps to claim strength.
- **Cost and latency** report mean incremental diagnosis cost in USD, including compute and billed model usage, and p50/p95 wall-clock time from input snapshot availability to a terminal result. Include retries and timeouts. Use the same execution environment and document the pricing and timing methods.

Report all metrics with denominators, including overall and baseline-eligible results, plus breakdowns by failure class, event type, and evidence completeness. Record baseline selection accuracy separately from RCA accuracy. In the live pilot, collect report counts and usefulness feedback with response denominators.

## Gates

These are initial release thresholds. Freeze them in a dated protocol before opening held-out labels or results. Use the existing TraceRoot path for the first development scorecard and record its current limitations. All gates apply to the external comparative RCA release.

| Gate | Pass criteria |
|---|---|
| E0 — Benchmark ready | Freeze the corpus split, label rubric, four runnable arms, metric implementations, and release thresholds. Replay all four arms on the development set and publish their paired results. Exercise each metric with a known failure case. |
| P0 — Evidence integrity | All citation round-trip, redaction, authorization, duplicate delivery, and retry fixtures pass. Every causal or comparative claim in the release candidate references its supporting evidence, including the comparison inputs when applicable. |
| P1 — Passing-run value | On the adjudicated baseline-eligible held-out cohort, C exceeds D by **at least 5 percentage points** in top-1 accuracy, with the paired 95% interval above zero and no increase in false confidence in that cohort. Withhold comparative RCA if this gate fails. |
| External release — Accuracy and reliability | On the adjudicated held-out cohort, C exceeds both A and B by **at least 5 percentage points** in top-1 accuracy, with paired 95% intervals above zero. Require **at least 95%** evidence support, **at least 80%** correct abstention on unresolved families, **at least 70%** diagnosis coverage on adjudicated families, and **at most 5%** false confidence overall. |
| External release — Cost and latency | C's mean diagnosis cost is **at least 20% lower** than B's, with **p95 at or below 30 seconds** from snapshot availability. Report p50 for every arm as well. |
| External release — Severe outcomes and live proof | Zero fabricated citations, unsupported strong causal claims, private-data disclosures, or cross-tenant access in held-out and adversarial evaluation. Complete live collection and recovery proof and the [deployment checks](08-implementation.md#deployment-proof). |

A failed external gate keeps the candidate in the controlled pilot. After tuning on held-out outcomes, use a fresh held-out cohort for a new release decision. Changes to model versions, rules, or evaluation design require a new version of the protocol and candidate.

## Run the evaluation workflow

Use a directory for benchmark artifacts and keep evidence snapshots and case-level scorecards out of version control until they have been reviewed for redistribution. Public job logs can contain credentials and personal information. Collection applies TraceRoot's pattern redaction. Review the redacted snapshot before sending any log tail to the model provider.

```powershell
New-Item -ItemType Directory -Force eval-work
python -m traceroot.cli eval-discover eval-work/sampling.json OWNER/REPO OTHER/REPO --per-repo 20 --pages 3
python -m traceroot.cli eval-collect eval-work/sampling.json eval-work/evidence.json
python -m traceroot.cli eval-label-template eval-work/evidence.json eval-work/labels.json
# Review the evidence and complete labels.json before freezing.
python -m traceroot.cli eval-freeze eval-work/evidence.json eval-work/labels.json eval-work/corpus.json
python -m traceroot.cli eval-benchmark eval-work/corpus.json eval-work/scorecard.json --split development --model MODEL_ID --input-per-million INPUT_USD --output-per-million OUTPUT_USD --compute-per-hour COMPUTE_USD --max-model-calls MAX_CALLS
```

Discovery takes recent completed runs from public repositories. Review the manifest for sampling balance, edit its explicit run and attempt selectors where needed, and keep the manifest alongside the frozen corpus. Set `TRACEROOT_GITHUB_TOKEN` to a read-only token with Actions access when log downloads or API limits require authentication. The evidence snapshot records excluded attempts and unavailable job logs. If a deliberately instrumented public workflow already submitted verified checkout evidence to TraceRoot, pass `--checkout-db PATH` to collection to import matching attestations and freeze GitHub ancestry. Public run head SHAs stay unverified.

Label every collected case, assign related attempts a shared family ID and split, and select one representative per family. Assign all cases from a repository to the same split. Use one-based canonical log lines in `supporting_spans` objects with `job_id`, `line_start`, and `line_end`. Record source or fix references in `adjudication`. Leave `accepted_causes` empty only for unresolved cases. Freeze validates the labels, citations, repository and family boundaries, and snapshot checksum.

Set `TRACEROOT_MODEL_API_KEY` for the OpenAI baseline. Supply an explicit model ID and the benchmark's documented prices. The cap must cover three model trials per selected family. The log-tail runner sends only numbered lines for the failed jobs. Full TraceRoot and the ablation remain deterministic. The scorecard reports preliminary accuracy against entered aliases, citation resolvability, abstention, false confidence by alias, timing, costs when provider usage is available, and paired comparisons. Reviewers still need to adjudicate semantic correctness and evidence support. The current TraceRoot verifier can emit cited observations and a passing-run comparison while abstaining from root cause. Treat that behavior as an evaluation result.

## Required evaluation artifacts

Version the sampling manifest, evidence references, label rubric, reviewer adjudications, split, runner configuration, and dated protocol. Publish redacted incident-level scores, paired results with denominators and intervals, failure analysis, cost and timing methods, and a release decision. Keep the existing adversarial scenarios for secret-bearing inputs, malicious archives/XML, prompt injection, access control, forged reports, ambiguous baselines, and citation deletion.
