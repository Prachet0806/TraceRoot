# Phase 2 — live GitHub collection plan

**Goal:** prove one controlled GitHub App installation can collect real push
workflow attempts and publish cited deterministic reports without identity
mixing, unsafe retention or unrecoverable missed deliveries. This phase does
not enable baseline causal claims, JUnit history or model processing.
The [Phase 1 workflow shape](LOCAL_PILOT.md#supported-phase-1-workflow) is the intake baseline.

## Prerequisites and scope

1. Use a dedicated test repository and a reviewed Python/pytest workflow on a
   protected branch. Record the numeric repository, installation and workflow
   IDs. Configure `TRACEROOT_ALLOWED_WORKFLOW_IDS` for that workflow only.
2. Create the GitHub App with Actions read access and only the `workflow_run`
   and installation events needed by the collector. Keep the private key in a
   secret mount or host file, and rotate installation tokens in memory.
3. Use a disposable HTTPS staging endpoint with a private report API. Restrict
   initial access to named testers. Record the staging host, deployment commit,
   redaction policy version, workflow file SHA and retention policy.
4. Freeze expected observations for the cases below before running them. Store
   sanitized run IDs, attempt IDs, delivery IDs, evidence hashes and results;
   do not store raw secrets in the test report.

## Work packages and acceptance

| Package | Implementation and experiment | Required evidence |
|---|---|---|
| App and webhook | Install on the test repository; validate HMAC before parsing; check installation, repository and workflow identity; enqueue before 2xx. | One valid completed delivery queues once; bad signature, other repo/workflow and wrong installation queue nothing. Duplicate delivery returns the same logical work. |
| Attempt collector | Fetch the exact attempt and its paginated jobs; verify repository/run/job IDs; bound log downloads and handle redirect without forwarding the token. | One success, one failure and a rerun have distinct attempt/job rows; failure citations resolve to redacted log spans. |
| Missing evidence | Force expired/missing, oversized and malformed log responses with transport fixtures and a controlled live run where possible. | Typed partial/missing result and an inconclusive report; no fabricated observation or secret in errors. |
| Recovery | Kill worker before and after claim, fetch, evidence commit and publication; repeat webhook; simulate rate limit and token expiry. Reconcile a missed delivery. | One logical attempt/report after restart; bounded retries; no stuck lease; missed run discovered within the documented scan window. |
| Revocation | Suspend/delete the App installation while work is pending and while a user holds a token. | No further fetch after observed revocation; queued work terminates; API reads and job submissions are denied; audit entry remains. |
| Operations | Exercise health, alerts, backup, restore and evidence deletion on staging. | Restored copy returns the same report/hash; deleted evidence cannot be retrieved from the active system or the documented backup lifecycle. |

GitHub's webhook guidance requires prompt 2xx acknowledgement. Failed webhook
deliveries are not automatically retried, so reconciliation and operator
redelivery are both part of recovery. The documented scan window: each
reconciliation scan covers the newest 300 completed runs of the repository
(30 per page, 10 pages), and the staging worker scans every
`TRACEROOT_RECONCILE_INTERVAL_SECONDS` (900 s by default). The collector uses the attempt-specific
jobs API and Actions read permission.

## Controlled run matrix

1. Passing push on the protected branch.
2. Failing pytest assertion with a resolvable citation.
3. Failing Python traceback with a resolvable citation.
4. Rerun of the failed workflow, same run ID and new attempt number.
5. Multi-job run with one failed and one successful job.
6. Matrix legs sharing a job name but carrying distinct GitHub job IDs.
7. Duplicate delivery and manual redelivery with the same delivery GUID.
8. Delivery missed during API downtime, recovered through reconciliation.
9. Rate-limited API response followed by delayed successful retry.
10. Installation revocation during pending work.

For every case, compare the report's repository/run/attempt/job IDs to GitHub's
API response and resolve every cited span by evidence ID and canonical hash.
Record elapsed time, API calls, retries, redaction findings and missing fields.

## Decision gate

Phase 2 passes only when all ten controlled cases have recorded expected
outcomes, no cross-attempt or cross-repository mixing occurs, retry and
revocation behavior converge, and a tester can retrieve a cited report from
the staging API after a restart. Any private-data exposure, fabricated citation
or unauthorized read fails the gate. If GitHub metadata differs from the
fixture assumptions, update the contract and rerun the affected cases before
starting Phase 3 comparison work.

## Owners and dependencies

The project owner supplies the test repository, GitHub App installation and
staging endpoint. Engineering owns the collector, queue, evidence and API
tests. A reviewer independent of the implementation checks the ten sanitized
case records and the negative security cases. Phase 3 depends on the exact
attempt/job identities and checkout provenance produced here.

Engineering readiness per package and case is tracked in
[phase2/READINESS.md](phase2/READINESS.md). The owner's ordered steps, the
sample test repository and the case recorder usage are in
[phase2/OWNER_CHECKLIST.md](phase2/OWNER_CHECKLIST.md).
