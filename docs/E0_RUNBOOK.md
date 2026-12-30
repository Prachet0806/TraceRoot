# E0 benchmark runbook

This runbook turns the [evaluation protocol](07-evaluation.md) into commands. It
covers collecting public runs, labelling them with two reviewers, freezing the
corpus and protocol, running the development scorecard, blinded review, and
evaluating the gates. Artifacts go under `eval-work/`, which Git ignores. Public
logs can contain secrets, so review redacted snapshots before you share or
commit them.

## 0. What is already frozen

| Artifact | Value |
|---|---|
| Baseline build | `eval-work/freezes/e0-baseline`, freeze SHA `5017fbad…0c6d`, taken 2026-12-10T05:23:55Z from HEAD `75432c1` plus uncommitted work |
| Rule registry | [`fixtures/eval/rule_sources.json`](../fixtures/eval/rule_sources.json): 14 mechanism rules, all `PRE_FREEZE_UNRECORDED` |
| Sampling plan | [`fixtures/eval/sampling_plan.json`](../fixtures/eval/sampling_plan.json): 26 candidate repositories |

Verify the freeze at any time with `python -m traceroot.eval_cli verify-build eval-work/freezes/e0-baseline`.

## 1. Close the contamination gap (owner, once)

Several mechanism rules in `traceroot/direct_diagnosis.py` and
`traceroot/terminal_evidence.py` are narrow enough that they were probably written
from specific public runs. For each rule in `rule_sources.json`, add the
repositories (and run IDs, if known) whose logs you looked at:

```json
{"rule_id": "sphinx-linkcheck-warnings", "provenance": "PRE_FREEZE",
 "sources": [{"repository": "owner/repo", "run_id": 123}], "notes": ""}
```

Those repositories are then forced into the development split. If you can't
reconstruct sources, leave the rule `PRE_FREEZE_UNRECORDED`. In that case, the
held-out cohort **must** come from runs that started after the rule freeze
(`--created-after 2026-12-10T05:23:55Z`). That is the only remaining guarantee
that no held-out run informed a rule.

From now on, every new rule must use `"provenance": "DEVELOPMENT_SPLIT"` and
cite development case IDs. `tests/test_eval_protocol.py` fails if a
`Mechanism("…")` rule in code is missing from the registry.

## 2. Collect

Set a read-only token. A fine-grained token with public-repository read access is enough; job
logs return 403 without authentication, and anonymous calls are limited to 60 per hour.

```powershell
$env:TRACEROOT_GITHUB_TOKEN = "<read-only token>"
New-Item -ItemType Directory -Force eval-work
# Development pool: any time window.
python -m traceroot.eval_cli plan-discover fixtures/eval/sampling_plan.json eval-work/sampling-dev.json --pages 3
# Held-out pool: only failures after the rule freeze (collect this later, once runs have accumulated).
python -m traceroot.eval_cli plan-discover fixtures/eval/sampling_plan.json eval-work/sampling-held.json --pages 3 --created-after 2026-12-10T05:23:55Z
```

Review each manifest for balance across languages and failure types. Drop
duplicates, and keep at most about 10 failures per repository. Then collect:

```powershell
python -m traceroot.cli eval-collect eval-work/sampling-dev.json eval-work/evidence.json --cache-dir eval-work/cache
```

If GitHub rate-limits the run, wait for the reset and repeat the same command.
`--cache-dir` keeps redacted attempts, so collection resumes where it stopped.
One snapshot file must hold every case you'll label. If you collect the two
pools separately, merge the manifests' `samples` into one manifest first.

## 3. Label with two reviewers

```powershell
python -m traceroot.cli eval-label-template eval-work/evidence.json eval-work/labels-alice.json
Copy-Item eval-work/labels-alice.json eval-work/labels-bob.json
```

Each reviewer works independently in their own file and never sees system
outputs. For each case they fill in: `category`, `ground_truth`,
`failed_job_id`, `failed_step_number`, `accepted_causes` (several phrasings of
the same cause), `supporting_spans` (one-based lines), `confounds`,
`missing_evidence`, `baseline_eligible`, `expected_baseline_job_id`, their name
in `reviewers`, and a short `adjudication` note citing a fix commit or reasoning.
Use `unresolved` honestly; the gates need at least 15 unresolved held-out families.
Group reruns and near-duplicates under one `family_id`, with one `representative`.

```powershell
python -m traceroot.eval_cli merge-reviews eval-work/labels-alice.json eval-work/labels-bob.json eval-work/labels-merged.json
```

The merge reports Cohen's kappa on category and lists disagreements. Disputed
cases get `adjudication: null`, so freezing fails until a third person (or both
reviewers together) resolves each one and writes the decision.

## 4. Split, freeze and check

```powershell
python -m traceroot.eval_cli assign-splits eval-work/evidence.json eval-work/labels-merged.json eval-work/labels-split.json --seed e0-2026-12 --held-out-fraction 0.4 --held-out-after 2026-12-10T05:23:55Z
python -m traceroot.cli eval-freeze eval-work/evidence.json eval-work/labels-split.json eval-work/corpus.json
python -m traceroot.eval_cli composition eval-work/corpus.json
python -m traceroot.eval_cli contamination eval-work/corpus.json --rule-freeze-time 2026-12-10T05:23:55Z > eval-work/contamination.json
```

Splits are assigned per repository and are deterministic for a given seed.
Rule-source repositories always go to development. If `composition` shows a
held-out shortfall (60 families, 30 baseline-eligible adjudicated, 15 unresolved),
collect more **before** opening the holdout.

## 5. Freeze the protocol and run the development scorecard

```powershell
python -m traceroot.eval_cli freeze-protocol eval-work/corpus.json eval-work/freezes/e0-baseline eval-work/protocol.json --model <pinned model id>
$env:TRACEROOT_MODEL_API_KEY = "<provider key>"
python -m traceroot.cli eval-benchmark eval-work/corpus.json eval-work/scorecard-dev.json --split development --model <pinned model id> --input-per-million <USD> --output-per-million <USD> --compute-per-hour <USD> --max-model-calls <3 x families>
```

Arm B currently calls the OpenAI Chat Completions adapter. Pin the model and
its price in the protocol before running.

## 6. Blinded review and gates

```powershell
python -m traceroot.eval_cli review-export eval-work/scorecard-dev.json eval-work/corpus.json eval-work/review-sheet.json eval-work/review-key.json
```

Give reviewers only `review-sheet.json`; keep `review-key.json` private. For each
item they set `semantic_correct` (top causes only) and `claim_supported`. Then:

```powershell
python -m traceroot.eval_cli review-apply eval-work/scorecard-dev.json eval-work/review-sheet.json eval-work/review-key.json eval-work/scorecard-dev-reviewed.json
python -m traceroot.eval_cli gates eval-work/scorecard-dev-reviewed.json eval-work/protocol.json --contamination eval-work/contamination.json
```

On the development split, P1 and the release gates always report FAIL, because
they require the held-out split. Read the development scorecard for direction,
not for a release decision.

## 7. Iterate on development data (Phase 3)

After changing rules, rerun the development benchmark and compare:

```powershell
python -m traceroot.eval_cli compare-builds eval-work/scorecard-dev.json eval-work/scorecard-dev-v2.json
```

`ACCEPT` requires at least one gained family, no lost families, no new diagnosis on an
unresolved family, and no citation regression. `compare-builds` refuses held-out scorecards.

## 8. Open the holdout once

```powershell
python -m traceroot.cli eval-benchmark eval-work/corpus.json eval-work/scorecard-held.json --split held_out --protocol eval-work/protocol.json --holdout-ledger eval-work/holdout-ledger.json --model <same> --input-per-million <same> --output-per-million <same> --compute-per-hour <same> --max-model-calls <N>
```

The held-out run refuses to start unless the protocol matches the corpus and the
minimums are met. It also records the opening in the ledger. A second opening of
the same cohort is refused; after tuning, collect a fresh cohort. Then repeat the
blinded review and `gates` with `--live-proof pass|fail` from Phase 2.
