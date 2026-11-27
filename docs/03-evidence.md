# 03 — Evidence, attribution and checkout contract

**Status:** P0 redacted log path specified. Job-authenticated report submission and checkout instrumentation require a live GitHub fixture before enablement.

## Evidence states and provenance

An `EvidenceVersion` records repository, run attempt, job (when attributable), source kind and reference, collection time, exact source SHA if known, redaction/parser versions, canonical content hash, storage location, lineage root, lifecycle and availability. The availability result is `AVAILABLE`, `PARTIAL`, `MISSING`, `EXPIRED`, `DELETED`, `QUARANTINED`, or `UNATTRIBUTED`. A span carries the evidence-version ID, canonical hash and offset unit. Derived observations point to the exact source versions, never a mutable “latest evidence” alias.

Raw bytes enter a bounded transient decoder. Enforce compressed/uncompressed size, file count, nesting, time, path and symlink limits before semantic parsing; disable XML external entities and network access. Redact text and decoded fields before semantic parsers, redact extracted typed fields again, then persist only canonical redacted evidence. Webhook metadata, artifact names, XML attributes, diffs, report output and model tool results use the same policy. Quarantine on redaction or decoding failure. Raw input, provider prompts and exception excerpts never enter application logs or queue payloads.

The initial collector uses GitHub's attempt-specific jobs endpoint and per-job log endpoint. It records missing or expired log access explicitly. This path does not need a JUnit artifact to produce a deterministic report.

## Test-report origin: job-authenticated submission

The v1.1 YAML manifest (`run_id`, attempt and job key inside an artifact) is **not proof** of producer identity. The [GitHub artifact API](https://docs.github.com/en/rest/actions/artifacts) associates an artifact with a workflow run; it does not expose an attempt/job producer contract. [OIDC claims](https://docs.github.com/en/actions/reference/security/oidc) include the token-minting job's `run_id`, `run_attempt`, `repository_id` and `check_run_id`. The following direct-submission protocol is proposed, not a verified deployed integration:

1. A supported test job runs tests, then a final step requests an OIDC token for the exact TraceRoot audience and POSTs bounded JUnit bytes directly to TraceRoot. The same endpoint also accepts a **metadata-only** checkout attestation when no JUnit report exists, so P1 comparison does not depend on enabling JUnit history. Do not print the token or include it in an artifact.
2. TraceRoot verifies OIDC signature against GitHub's issuer/JWKS, audience, expiry/issued-at, numeric repository ID, event and workflow policy. P0 accepts only an allowlisted push workflow on a configured protected branch. It extracts run ID, attempt and check-run ID from the **token**, not the request body.
3. TraceRoot fetches that attempt's jobs through the [attempt-specific jobs API](https://docs.github.com/en/rest/actions/workflow-jobs). It matches the OIDC `check_run_id` to the job's `check_run_url`; this relationship must be proven in the live fixture. The job ID/matrix identity comes from the matched API result, not from an artifact filename or job key.
4. TraceRoot binds the received bytes to that authenticated job and attempt, applies bounded decoding and redaction, records a content digest, and stores the OIDC claim summary plus job API response as provenance. It never persists the bearer token.
5. The client sends an idempotency key bound to `(repository, run, attempt, check-run ID, payload kind, payload digest)`. TraceRoot retains a non-reversible token hash for the token lifetime and rejects reuse with a different payload. A duplicate identical submission is idempotent. A changed digest for the same logical report is a new version requiring explicit reconciliation; a missing claim or API mismatch yields `UNATTRIBUTED` or `QUARANTINED`.

The token establishes which job **submitted** the bytes, not whether the test result is truthful or which process generated it. Code running in that job can potentially make the same request. Mark the source `JOB_SUBMITTED`, not “cryptographically proven test result.” P0 rejects job-submitted JUnit from fork and other untrusted PR workflows; their GitHub logs may still contribute current-run observations. A future isolated PR policy cannot promote such reports to repository memory, flakiness statistics or trusted historical labels. A trusted-workflow policy and actual claim availability must be checked before enabling `JOB_SUBMITTED` for a tenant.

GitHub artifact collection can be retained for run-level context. The [upload action](https://github.com/actions/upload-artifact) exposes artifact ID and digest, but a job-sent receipt naming those values still proves only that the job **attested** an artifact, not that it created it. Such an artifact remains `RUN_ASSOCIATED_ONLY` unless a separate producer-binding experiment succeeds. The MVP can ship its log-based P0 slice while direct submission is tested. It must not describe JUnit comparison as available until a two-attempt, multi-matrix-leg and adversarial-submission fixture passes.

## Checkout identity

`workflow_run.head_sha`, a PR merge ref, and `workflow_sha` have different meanings. The latter identifies the workflow file, not necessarily the code a custom checkout step tested. Track checkout provenance as:

| State | Meaning | Baseline ancestry use |
|---|---|---|
| `INSTRUMENTED_CHECKOUT` | A supported, reviewed workflow captures `git rev-parse HEAD` immediately before and after the test command, records the workflow file SHA and job-authenticated submission, and both SHAs agree | Eligible subject to the workflow policy and API ancestry checks |
| `JOB_REPORTED` | A job reports a SHA but workflow steps can change checkout outside the supported instrumentation | No ancestry-based selection |
| `EVENT_SHA_ONLY` | Only GitHub event/head/merge SHA is known | No ancestry-based selection |
| `UNKNOWN` | No reliable checkout evidence | No ancestry-based selection |

Even `INSTRUMENTED_CHECKOUT` is an operational attestation, not proof of every file actually executed. It is valid only for an allowlisted workflow shape that controls when the test command runs and records the value at the execution boundary. If a workflow checks out another ref between measurements, uses generated code, or runs multiple checkouts, report the tested source as qualified or unknown. Record the exact diff retrieval status; never substitute PR head for a tested merge SHA.

## Deletion and model transfer

Evidence expiry disables content retrieval but preserves a non-content citation tombstone when policy allows. Deletion invalidates dependent spans, observations, snapshots, search entries and memory, and purges cached Markdown/JSON reports. A model gateway checks tenant opt-in, provider configuration and redaction status on every invocation and tool result; no stored context reference bypasses deletion. Document the remaining provider-side retention limit to the tenant.

## Acceptance and counterexamples

- Two attempts of one run submit identical report names: token claims bind distinct attempt numbers, and results never cross attempts.
- Two matrix legs share `github.job`: OIDC check-run IDs distinguish their submissions; a name-only manifest does not.
- A receipt names another job's artifact: the artifact stays `RUN_ASSOCIATED_ONLY`; no per-job result is attached from that receipt.
- A forged request body declares a different run: token/API mismatch rejects it.
- Archive digest matches but XML expands entities or exceeds limits: evidence is quarantined and never parsed.
- Custom checkout selects another ref: event SHA is retained as event metadata; checkout state is `JOB_REPORTED` or `UNKNOWN`, so ancestry-based baseline selection abstains.

**Open live proof:** confirm OIDC claim availability and `check_run_id` ↔ attempt-job API mapping, fork behavior, reruns, matrix identity and direct-upload size/timeout behavior. Until these pass, mark direct submission experimental and keep JUnit history disabled in release claims. An artifact-receipt variant would additionally need proof of producer binding before it could supply job-level history.
