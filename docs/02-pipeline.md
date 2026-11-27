# 02 — Pipeline and recovery contract

**Status:** P0 behavior specified; queue-library transaction experiment open.

## State model

Keep three orthogonal fields on a run analysis:

| Field | Values | Meaning |
|---|---|---|
| `stage` | `CREATED`, `COLLECTING`, `PARSING`, `GROUPING`, `COMPARING`, `VERIFYING`, `PUBLISHING`, `PUBLISHED` | Monotonic work progression for one analysis revision |
| `wait_reason` | null, `GITHUB_RATE_LIMIT`, `EVIDENCE_FETCH`, `BASELINE_EVIDENCE`, `MODEL_BUDGET` | Temporary block with deadline/next retry |
| `outcome` | null, `COMPLETE`, `PARTIAL`, `INCONCLUSIVE`, `FAILED`, `CANCELLED` | Terminal result of that revision |

`RunAttempt` holds immutable GitHub execution facts. `RunAnalysis` holds `analysis_id`, `run_attempt_id`, `revision`, `stage`, `wait_reason`, `outcome`, `input_watermark`, and timestamps. Only `RunAnalysis` moves. A later rerun is a new RunAttempt; late evidence for the same attempt creates a new RunAnalysis revision. `PUBLISHED` is terminal for one revision. Group work may finish independently; deterministic publication must not wait for AI.

Allowed stage transitions are forward only. A wait reason can be set or cleared without changing stage. A timed-out evidence request records `MISSING` or `PARTIAL`, clears the wait, and proceeds. Cancellation due to uninstall is terminal and blocks new external fetches. Any retry of a terminal revision creates a new revision with an explicit trigger.

## Command contract

Every durable command carries `command_id`, `repository_id`, `run_attempt_id`, `analysis_id`, `kind`, `schema_version`, `idempotency_key`, `attempt_count`, `not_before`, `deadline`, and a bounded payload of IDs only. Raw logs, tokens, model prompts and artifacts are never queue payloads. The handler reads current authorized state in a transaction and returns one of `APPLIED`, `ALREADY_APPLIED`, `WAITING(reason,deadline)`, `PERMANENT_FAILURE(code)`, or `RETRYABLE_FAILURE(code,not_before)`.

P0 commands: `reconcile_attempt`, `collect_job_metadata`, `collect_redacted_job_evidence`, `parse_job`, `group_observations`, `seal_snapshot`, `publish_deterministic_report`. P1 adds `shortlist_baselines`, `collect_baseline_evidence`, and `decide_baseline`. Later commands are introduced only with their subsystem.

Idempotency keys include command kind, analysis revision, job/target ID and processing-version tuple. A repeat handler must produce the same canonical record IDs or `ALREADY_APPLIED`. A parser-version change creates a new analysis revision rather than silently replacing old observations. No provider call is promised exactly-once.

## Transaction boundaries

1. Webhook: verify signature; persist deduplicated delivery ID and a bounded notification record; atomically record queue intent; acknowledge promptly. GitHub API data is re-fetched for execution facts.
2. Domain transition: lock the relevant analysis row; validate expected version; persist the new state and queue intent in one transaction; release lock before external I/O.
3. Publication: lock group/analysis revision; validate sealed snapshot and same-repository links; insert Diagnosis/report pointer and audit event atomically. Report rendering uses the sealed snapshot only.

P0 must test whether the chosen PostgreSQL queue can enqueue inside the same transaction as the domain row. If yes, use that. If no, use an outbox with unique event IDs, a leased dispatcher and deduplicated enqueue. The architecture diagram in v1.1 depicts this fallback, not a mandate to operate both. A queue worker can run more than once after a crash; commit-before-ack and ack-before-commit cases must both converge without duplicate publications.

## Recovery and operational outcomes

| Failure | Result |
|---|---|
| Duplicate webhook | Same delivery row; reconcile attempt once by identity |
| Missed webhook | Cursor-based reconciliation discovers attempt within bounded overlap; no raw payload needed |
| Rate limit/temporary GitHub error | Persist wait reason and retry time; preserve deterministic partial evidence |
| Missing/expired log | Record evidence state; publish partial or inconclusive report |
| Malformed hostile input | Quarantine evidence; parser returns typed unsupported/invalid outcome |
| Worker crash after DB commit | Replayed command returns `ALREADY_APPLIED` or resumes from durable stage |
| Worker crash during model call | Invocation `OUTCOME_UNKNOWN`; bounded retry/cost policy; deterministic report remains |
| Installation revoked | Stop fetches, cancel eligible commands, enforce retention policy and audit |

Retries are bounded by class and wall-clock deadline, with backoff and jitter. Authentication failures, revoked installations, invalid signatures and deterministic schema failures are permanent. Dead-letter entries expose reason and redacted context for operator action. A budget is reserved transactionally before a model call, settled after response, and may charge a bounded unknown-outcome reserve.

## Acceptance cases

- Inject a crash at every transaction/ack boundary. Exactly one logical RunAttempt, EvidenceVersion, sealed snapshot and published Diagnosis exist after recovery.
- Deliver the same webhook three times; one attempt analysis is scheduled, with all deliveries auditable.
- Remove a log and force a baseline timeout; report is published with explicit missing evidence and no invented match.
- Revoke installation while collection waits; no new GitHub fetch occurs after revocation is observed.
- Add late evidence after publication; a new RunAnalysis and snapshot appear, while the old report still resolves its old input set.
