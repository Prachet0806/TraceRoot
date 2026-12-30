# Phase 2 engineering readiness

**Audited:** 10 December 2026, against [the Phase 2 plan](../PHASE2_LIVE_COLLECTION_PLAN.md).
**Local suite:** `python -m unittest discover -s tests` passes. Phase 2 tests are in
`tests/test_phase2_collection.py` and `tests/test_phase2_record.py`. They use fake
transports only.

Status key: **ready** means the code and a local test exist, so only the live run is
left. **Ready-with-limits** means it works but has a documented limitation the
reviewer should know about. **Gap** means engineering work is still open.

## Work packages

| Package | Status | Code | Local tests | Notes |
|---|---|---|---|---|
| App and webhook | ready | `traceroot/webhook.py` (`accept_webhook`, `revoke_installation`), `traceroot/server.py` (`POST /api/v1/webhooks/github`) | `test_webhook.py`, `test_phase2_collection.py::QueueTests` | HMAC is checked before parsing. Repository ID, owner/name, workflow allowlist and installation ID are all checked. A registered installation ID must match `installation.id`, otherwise the result is `IGNORED_INSTALLATION`. The work item is committed before the 202 response. A duplicate GUID returns the same `work_id`. `installation` (`deleted`/`suspend`) and `installation_repositories` (`removed`) revoke access. |
| Attempt collector | ready | `traceroot/github.py` (`collect_attempt`, `get_attempt_metadata`) | `test_github.py`, `CollectorErrorTests` | Uses the attempt-specific jobs API, paginated with 100 jobs per page and at most 500 jobs. Run, repository and job run-ID identity are verified. Log size is bounded at 2 MB. The redirect is followed manually, only to `*.githubusercontent.com` or `*.blob.core.windows.net` over HTTPS with no userinfo, and **without** the `Authorization` header. |
| Missing evidence | ready | `github.py` (`collect_attempt`), `ingestion.py`, `report.py` | `test_missing_expired_oversized_and_malformed_logs_are_typed`, `test_missing_log_publishes_inconclusive_report_with_the_gap`, `test_transient_collection_error_is_bounded_and_publishes_nothing` | A missing (404/410), oversized or non-UTF-8 log is recorded on the job as `log_status: UNAVAILABLE` with a reason. Ingestion stores the evidence as `MISSING`, and the report is published as `INCONCLUSIVE` with `evidence_completeness` `MISSING` or `PARTIAL`, the job marked, and the reason in its limits. No observation is fabricated and the reason contains no secrets. Transient errors (5xx, rate limits, auth) still raise and get bounded retries. |
| Recovery | ready | `webhook.py` (`work_once` leases, `reconcile_repository`, `run_work_loop`), `faults.py` | `test_crash_after_claim_and_after_commit_converge`, `test_reconcile_rearms_transient_failure_but_not_revocation`, `test_work_loop_*`, `FaultInjectionTests`, `test_reconciliation_and_api.py` | Leases expire after 120 s and are reclaimed. Replay after an evidence commit returns the same report. A 401 requeues the item and drops the cached token; it does not revoke. Rate limits honour `Retry-After` and `X-RateLimit-Reset`, capped at 1 h. Reconciliation also re-arms transient `FAILED` items. **Scan window:** each scan covers the newest `30 × 10 = 300` completed runs of the repository (`DEFAULT_RECONCILE_*`). The worker scans every `TRACEROOT_RECONCILE_INTERVAL_SECONDS` (staging default 900 s). A missed run is found within one interval as long as fewer than 300 newer completed runs exist. Rate limits are hard to trigger live, so `TRACEROOT_PHASE2_FAULT=rate_limit_once:SECONDS` injects one. |
| Revocation | ready | `webhook.py` (`revoke_installation`, `run_work_loop`), `app_auth.py` (`InstallationUnavailableError`), `github.py` (403 "installation … suspended") | `test_installation_suspend_and_repository_removal_revoke`, `test_suspend_event_revokes_whole_installation`, `test_work_loop_rotates_token_and_observes_revocation`, `test_refused_mint_is_installation_unavailable`, `test_reconciliation_and_api.py::test_installation_revocation_webhook` | Revocation marks the repository `REVOKED`, deletes roles, fails queued work, cancels unpublished analyses and writes an audit entry. API reads return a neutral 404. OIDC job submissions require `installation_status='ACTIVE'` (`evidence.py`). A refused token mint (403/404) also revokes the configured installation. Revocation is sticky: `unsuspend`/`added` do not re-activate. |
| Operations | ready-with-limits | `docker-compose.staging.yml`, `nginx/nginx.conf`, `scripts/alert_check.py`, `scripts/pilot_snapshot.py`, `scripts/backup.sh`/`restore.sh`, `cli.py delete-evidence`, `server.py vacuum_database`, `scripts/phase2_record.py check-deletion` | `OperationsTests`, `test_check_deletion_reports_backups` | Health, queue lag and stuck-lease alerts, snapshot and restore with the same report and hash, evidence deletion with `VACUUM`, and a backup-lifecycle check. **Limits:** `monitoring/alerts.yml` names Prometheus metrics that nothing exports. On staging, `alert_check.py` (exit code 1) is the alert mechanism. `nginx.conf` has only been checked for syntax by review here (no local nginx). `docker compose config` validates the overlay. |

## Controlled run matrix

| # | Case | Status | How it is produced | Local evidence |
|---|---|---|---|---|
| 1 | Passing push | ready | `scenario.txt=pass` in [test-repo](test-repo/) | `test_signature_dedup_queue_and_work` (pipeline), recorder tests |
| 2 | pytest assertion with resolvable citation | ready | `assertion` | `PYTEST_FAILURE` observation; recorder resolves the span by evidence ID and canonical hash (`test_matching_attempt_passes_and_is_sanitized`) |
| 3 | Python traceback with resolvable citation | ready | `traceback` (job `smoke`) | `PYTHON_TRACEBACK` observation (log parser), recorder |
| 4 | Rerun: same run ID, new attempt | ready | `rerun` fails on attempt 1 and passes on attempt 2 (`GITHUB_RUN_ATTEMPT`) | `test_duplicate_and_redelivery_return_same_logical_work` (attempt 2 gets its own work item and rows) |
| 5 | One failed and one successful job | ready | `assertion` or `multijob` (4 jobs, 1 fails) | recorder `failed_job_count`/`job_count` |
| 6 | Matrix legs sharing a name, distinct job IDs | ready | `matrix` (job `name: matrix-leg`, shards a/b) | `test_paginated_jobs_and_matrix_legs_keep_distinct_ids`, recorder `duplicate_job_names` |
| 7 | Duplicate delivery and manual redelivery, same GUID | ready | GitHub UI **Redeliver** | `test_duplicate_and_redelivery_return_same_logical_work` |
| 8 | Missed delivery during downtime, reconciled | ready | Stop the `traceroot` container, push, restart. Wait one reconcile interval or run `reconcile` | `test_reconcile_*`, `test_work_loop_survives_token_errors_and_reconciles_on_interval` |
| 9 | Rate limit, then delayed retry | ready (injected) | `TRACEROOT_PHASE2_FAULT=rate_limit_once:120` on the worker | `test_rate_limit_uses_reset_header_and_retry_after`, `FaultInjectionTests`, `test_reconcile_rate_limit_and_revocation` |
| 10 | Revocation during pending work | ready | Stop worker, push, suspend installation, start worker | revocation tests above; recorder offline record (`test_offline_revocation_record_and_failed_expectation`) |

Frozen expectations for every case are in [expectations/](expectations/). The
recorder takes them through `--expect`.

## Changed in this audit

* **401 no longer equals revocation.** `CredentialsRejectedError` requeues the item and the loop drops the cached token. Before this change, an expired token marked the repository `REVOKED` and deleted all roles.
* **Installation identity is now checked on `workflow_run`,** and `installation_repositories.removed` revokes the removed repositories.
* **Duplicate deliveries return the existing `work_id`.**
* **Reconciliation re-arms transient `FAILED` items.** Before this change, a delivered attempt whose retries ran out during an API outage was never collected.
* **The worker loop (`run_work_loop`) is hardened.** It survives token-mint errors instead of crash-looping, treats a refused mint as observed revocation, and runs reconciliation on an interval.
* **Rate-limit waits use `X-RateLimit-Reset`.** Secondary rate limits (403 with a "rate limit" message) and 429 are recognised.
* **Token providers can be invalidated,** and mint 403/404 raises `InstallationUnavailableError`, except a rate-limited 403, which is retried.
* **New staging overlay.** `docker-compose.staging.yml` adds an nginx TLS proxy, and the worker reads the App private key from a Compose secret. Before this, Compose supported only a raw token.
* **nginx routes the real webhook path.** It used to proxy a non-existent `/webhook`; it now proxies `/api/v1/webhooks/github` with a 1 MB body limit. `server_tokens` is off and there is a tester allowlist example.
* **`alert_check.py` queries real columns.** It used a non-existent `work_item.created_at`, so the check always fired. It now reports stale and stuck items, failed items and revoked repositories. The broken operator-token API probe is replaced by `TRACEROOT_ALERT_API_TOKEN`.
* **Deleted text is purged from the SQLite file.** Evidence deletion (CLI and API) now runs `VACUUM`. Before this, deleted text survived in free pages.
* **`pilot_snapshot.py` closes its connections.** It leaked file handles, which broke cleanup on Windows.
* **`backup.sh` works without the `sqlite3` CLI and can prune old archives.** Without the CLI it falls back to `pilot_snapshot.py`. `TRACEROOT_BACKUP_RETENTION_DAYS` sets the pruning age. `restore.sh` accepts binary snapshots.
* **New tools and fixtures:** `scripts/phase2_record.py` (case recorder plus deletion check), `traceroot/faults.py`, the sample test repository and the frozen expectations.

## Remaining gaps (not fixed here)

1. ~~No inconclusive report for missing logs~~ — fixed after the audit (see the Missing evidence row).
2. ~~Revocation has no re-activation command~~ — `register-repo ID OWNER NAME --reactivate` resumes a revoked repository and its queued work. Roles must be granted or synced again. Webhooks still never re-activate one.
3. **Prometheus rules in `monitoring/alerts.yml` have no exporter.** Use `alert_check.py` from cron on staging.
4. ~~`docs/LOCAL_PILOT.md` key-mount statement~~ — updated to point to the staging overlay.
5. **Not yet confirmed live, only assumed from GitHub's documentation:**
   * A suspended installation answers API calls with 403 "This installation has been suspended".
   * A UI redelivery reuses the delivery GUID.
   * The attempt jobs API returns every job of a "re-run failed jobs" attempt.

   Case records will confirm or refute these. Update the contract if they differ.
