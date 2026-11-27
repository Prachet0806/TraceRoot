# 07 — Evaluation protocol

**Status:** Measurement contract specified; corpus, labels and numerical release thresholds must be frozen before held-out evaluation.

## Question and unit

Primary product question: for the same CI incident, does structured history and evidence comparison improve failure localization, relevant-change identification and defensible explanation/abstention over failed-execution-only analysis? The independent unit is an **incident family**, not a model trial, run attempt or log excerpt. Repeated trials measure variance within that family.

## Corpus and labels

Target 80 incident families as a planning corpus, including at least 18 ambiguous/insufficient-evidence families. The number is not a statistical guarantee. Label outcome class, exact failed job/test/step, relevant change if demonstrable, alternative causes, required evidence spans, confounds, known missing data, and ground-truth quality (`CONTROLLED`, `CONFIRMED_FIX`, `REPEATED_OUTCOME`, `EXPERT_ADJUDICATED`, `UNRESOLVED`). An unresolved incident has no forced single-cause label. Two reviewers adjudicate disputed causes without seeing variant outputs.

Split by repository, issue family and time so near-duplicate failures, later fixes and historical knowledge cannot leak into the held-out cohort. A proposed 48 development / 32 held-out split is a starting allocation. Keep a separate adversarial suite for secret-bearing inputs, malicious archives/XML, prompt injection, unauthorized access, forged reports, ambiguous baselines and citation deletion. The suite tests controls, not statistical prevalence.

## Variants and procedure

The minimum paired comparison is:

| Variant | Inputs |
|---|---|
| A | Failed execution only, redacted with the same policy |
| B | Parsed observations and cited failure context |
| C | B plus eligible baseline and explicit deltas, or a no-baseline result |

Run on the same frozen incident snapshot, model version, temperature and cost cap. Where no eligible baseline exists, C must abstain from comparative claims rather than receive an invented comparator. Historical knowledge and agent tools are separate later ablations after C demonstrates value. Manual human time-to-diagnosis is measured on a sampled subset with a written task and timebox; it is not treated as ground truth.

At least three trials per held-out model variant estimate response variability. Report incident-level mean/majority and full trial dispersion without counting trials as independent incidents. Pre-register the rubric and analyze paired wins/losses/ties, not only aggregate accuracy. Use an incident-level paired bootstrap or exact paired interval and show denominators; with 32 held-out cases the interval may remain wide.

## Metrics and failure classes

Primary metrics: correct localization; relevant-change identification when a valid baseline exists; appropriate abstention; claim-evidence validity; confident-but-wrong causal claim rate. Secondary: evidence recall, confound coverage, citation availability, redaction recall/false positives, cost per incident, p50/p95 latency, duplicate invocations, recovery success and analyst usefulness. Stratify by event type, missing evidence, failure category and ground-truth quality. A correct refusal counts positively when the label is unresolved.

The evaluator flags four severe outcomes separately: unsupported strong causal claim, private-data disclosure, cross-tenant access, and fabricated citation. They are reviewed case by case and block release if observed. Zero observed severe outcomes in a limited sample is not a claim of zero real-world risk.

## Gates

1. **P0 engineering gate:** deterministic report facts and citations match fixtures; ingestion, redaction, authorization and retry tests pass. No accuracy claim from the first vertical slice.
2. **P1 value gate:** on development incidents with eligible baselines, C improves at least one primary outcome over A without a higher confident-but-wrong rate; publish paired counts, denominators, uncertainty and case review. If fewer than 30 independently labelled baseline-eligible incidents are available, call the result exploratory and extend the corpus.
3. **External-release gate:** run once on a frozen held-out cohort and adversarial suite; review every causal claim and every severe outcome; meet pre-registered cost, p95 latency, abstention and citation thresholds. If a threshold is not set in a dated evaluation protocol, the gate is not passable. A failed gate triggers revision and a new held-out cohort for the next release decision.

The previous fixed “10 or 15 percentage-point” development gates are treated as exploratory heuristics, not evidence of generalization. Gate decisions record effect size, interval, incident count, cost and qualitative error analysis. Model-provider changes or verification-rule changes require a new evaluation version.

## Required evaluation artifacts

Before held-out runs, write a dated protocol with exact metric definitions, minimum effect worth shipping, cost ceiling, p95 latency ceiling, permitted claim strengths, redaction/security pass criteria, model configuration, case inclusion rules and adjudication process. Afterward, publish an incident-level result table with sensitive content removed, paired counts and failures. Do not tune on the held-out cohort and reuse it as a fresh test.
