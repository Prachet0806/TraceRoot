# Phase 2 owner checklist

Do these steps in order. Engineering status is in [READINESS.md](READINESS.md).
Never paste secrets into issues, case records, shell history or command arguments.
Keep them in `.env` (mode 600) and in the private-key file.

## 1. Test repository

1. Create a dedicated repository (private is fine), for example `OWNER/traceroot-phase2`.
2. Copy the contents of [`docs/phase2/test-repo/`](test-repo/) to its root, including `.github/workflows/ci.yml`.
3. Review `ci.yml`. Replace each `actions/checkout@v4` with the reviewed full commit SHA.
4. Push to `main`. Then protect `main`:
   * block force pushes and deletion;
   * require a pull request before merging (a merge is a `push`, which triggers the workflow).
5. In **Settings → Actions → General**, set workflow permissions to **Read repository contents**, and disallow Actions from creating PRs.
6. Record these values:
   * repository ID: `gh api repos/OWNER/REPO --jq .id`
   * workflow ID: `gh api repos/OWNER/REPO/actions/workflows --jq '.workflows[]|select(.path==".github/workflows/ci.yml")|.id'`
   * workflow file blob SHA: `gh api repos/OWNER/REPO/contents/.github/workflows/ci.yml --jq .sha`

## 2. Staging host and TLS

1. Provision a disposable VM with Docker and Compose v2 and a DNS name (for example `traceroot-staging.example.com`). Open ports 80 and 443 only.
2. Obtain a certificate for that name, for example with `certbot certonly --standalone`.
3. Copy the certificate files into the repository checkout on the host:
   * full chain → `nginx/certs/server.crt`
   * key → `nginx/certs/server.key`, mode 600

   Both paths are git-ignored.
4. Optional: limit `/api/` to named testers with the commented `allow`/`deny` lines in `nginx/nginx.conf`.
5. Record the staging host and the deployed TraceRoot commit (`git rev-parse HEAD`).

## 3. GitHub App

1. Create the App in **Settings → Developer settings → GitHub Apps → New**.
2. Fill in these settings:
   * **Homepage URL:** any URL.
   * **Webhook:** active. URL `https://<staging-host>/api/v1/webhooks/github`.
   * **Webhook secret:** generate with `python -c "import secrets;print(secrets.token_urlsafe(32))"` and put the same value in `TRACEROOT_WEBHOOK_SECRET`. SSL verification stays enabled.
   * **Repository permissions:** Actions **Read-only**, Metadata **Read-only** (mandatory). Nothing else. No organization or account permissions.
   * **Subscribe to events:** **Workflow run** only. GitHub sends `installation` and `installation_repositories` to every App automatically; TraceRoot uses them for revocation.
   * **Where can this App be installed:** only on this account.
3. Record the App ID.
4. Generate a private key. Store it on the staging host outside the checkout, for example `/etc/traceroot/github-app.pem`. Then run `chown 1000:1000` and `chmod 0400` on it. The container user is UID 1000.
5. Install the App on **only** the test repository. Record the installation ID; it is the number in `…/settings/installations/<id>`.

## 4. Environment (`.env` on the staging host, mode 600)

```
TRACEROOT_WEBHOOK_SECRET=<webhook secret from step 3>
TRACEROOT_OPERATOR_TOKEN=            # optional legacy report token; random if used
TRACEROOT_ALLOWED_REPOSITORY_IDS=<repository ID>
TRACEROOT_ALLOWED_WORKFLOW_IDS=<workflow ID>
TRACEROOT_GITHUB_APP_ID=<App ID>
TRACEROOT_GITHUB_INSTALLATION_ID=<installation ID>
TRACEROOT_GITHUB_PRIVATE_KEY_FILE=/etc/traceroot/github-app.pem
TRACEROOT_RECONCILE_INTERVAL_SECONDS=900
TRACEROOT_PHASE2_FAULT=              # empty except during case 9
TRACEROOT_GITHUB_TOKEN=              # leave empty; the staging overlay ignores it
```

Retention policy: the repository default is 90 days. Set it with `set-policy` if different; the worker deletes older evidence at start and daily, so set it before starting the worker. Record the redaction policy version shown in reports (`redaction_version`).

## 5. Start and register

Define this alias for the rest of the checklist:

```
alias dc='docker compose -f docker-compose.yml -f docker-compose.staging.yml --profile github'
```

1. Start the stack:
   ```
   dc up -d --build
   curl -fsS https://<staging-host>/healthz                     # {"status": "ok"}
   ```
2. Register the repository. Include `--installation-id`; without it, identity and revocation checks cannot match the installation:
   ```
   dc exec traceroot python -m traceroot.cli register-repo <REPO_ID> <OWNER> <REPO> --installation-id <INSTALLATION_ID>
   ```
3. Give each named tester access, using their GitHub user ID and the UUID printed by `register-repo`:
   ```
   dc exec traceroot python -m traceroot.cli grant-role <GITHUB_USER_ID> <REPOSITORY_UUID> READER
   dc exec traceroot python -m traceroot.cli create-token <GITHUB_USER_ID>
   ```
   The token is printed once. Hand it to the tester privately.
4. Check the App: **Advanced → Recent Deliveries** should show the push-triggered `workflow_run` deliveries with HTTP 202.

## 6. Running and recording the ten cases

For each case:

1. Freeze the expectation file first. Files are in `docs/phase2/expectations/` and are copied into the image at `/app/phase2/expectations/`.
2. Merge a change that sets `scenario.txt`.
3. Wait for the run to complete and the worker to log `COMPLETED` (`dc logs -f worker`).
4. Find the run and attempt: `gh run list -R OWNER/REPO -w phase2-ci -L 1 --json databaseId,attempt,conclusion`
5. Record the case:

```
dc exec worker python scripts/phase2_record.py record --db /data/traceroot.sqlite3 \
  OWNER REPO <RUN_ID> <ATTEMPT> --case-id <N> \
  --expect /app/phase2/expectations/<file>.json \
  --staging-host <host> --deployment-commit <sha> --workflow-sha <blob sha> \
  --output /data/phase2-case-<N>.json
dc cp worker:/data/phase2-case-<N>.json ./phase2-records/
```

The recorder exits 0 for PASS or INCOMPLETE and 1 for FAIL. Its record contains:
* repository, run, attempt and job ID comparisons against GitHub's attempt API;
* a resolution of every citation by evidence ID and canonical hash;
* API call count, retries, timing, redaction marker counts and missing fields.

It contains no log text and no credentials.

| # | Scenario / action | Expectation file |
|---|---|---|
| 1 | `pass` | `case-01-pass.json` |
| 2 | `assertion` | `case-02-assertion.json` |
| 3 | `traceback` | `case-03-traceback.json` |
| 4 | `rerun`. After it fails, choose **Re-run all jobs** (or `gh run rerun <RUN_ID>`). Record attempt 1 and attempt 2 separately. | `case-04a-rerun-attempt1.json`, `case-04b-rerun-attempt2.json` |
| 5 | `multijob` | `case-05-multijob.json` |
| 6 | `matrix`. Both legs are named `matrix-leg` but have different job IDs. | `case-06-matrix.json` |
| 7 | In App **Recent Deliveries**, open the `workflow_run` `completed` delivery of the case 2 run and click **Redeliver**. The response body shows `DUPLICATE_DELIVERY` with the same `work_id`. Screenshot the response and re-record the run with case-id 7. | `case-07-duplicate-delivery.json` |
| 8 | `dc stop traceroot`, merge a failing scenario, wait until GitHub shows the delivery failed (502), then `dc start traceroot`. **Do not redeliver.** Wait up to one reconcile interval (900 s), or force a scan with `dc exec worker python -m traceroot.cli reconcile OWNER REPO --repository-id <REPO_ID>`. Note the time from run completion to discovery. | `case-08-missed-delivery.json` |
| 9 | Set `TRACEROOT_PHASE2_FAULT=rate_limit_once:120` and run `dc up -d worker`. Merge a failing scenario. The worker logs `FAULT_INJECTION_ACTIVE`, then `RATE_LIMITED` (retry_after ≈ 120), then `COMPLETED` after the delay. Then clear the variable and run `dc up -d worker` again. | `case-09-rate-limit.json` |
| 10 | Run this case **last**, because revocation is sticky. The steps are below this table. | `case-10-revocation.json` |

**Case 10 steps:**

1. Confirm the tester can fetch the case 2 report through the API.
2. `dc stop worker`, then merge a failing scenario. Confirm the item is pending:
   ```
   dc exec traceroot python -c "import sqlite3;print(sqlite3.connect('/data/traceroot.sqlite3').execute(\"select status from work_item order by not_before desc limit 1\").fetchall())"
   ```
   It should print `PENDING`.
3. Suspend the installation: **Settings → Applications → Installed GitHub Apps → Configure → Suspend**. You can also uninstall instead, as a variant.
4. Check that the tester's report request and `GET /api/v1/repositories` now return 404 or an empty list.
5. `dc start worker`. The logs should show `INSTALLATION_UNAVAILABLE` and no collection.
6. Record offline:
   ```
   … record … --offline --case-id 10 --expect /app/phase2/expectations/case-10-revocation.json
   ```

Tester API retrieval, using the token from step 5:

```
curl -H "Authorization: Bearer $TOKEN" https://<host>/api/v1/runs/<RUN_ID>/attempts
curl -H "Authorization: Bearer $TOKEN" https://<host>/api/v1/attempts/<ATTEMPT_UUID>/report
```

## 7. Operations drill on staging (before case 10)

* **Health and alerts.** Schedule this in cron every 5 minutes and alert on exit code 1:
  ```
  dc exec -T traceroot python scripts/alert_check.py --url http://127.0.0.1:8080 --db-path /data/traceroot.sqlite3
  ```
  To prove the alert fires, stop the worker and push. After 15 minutes `stale_items` should be greater than 0.
* **Backup.** Take a snapshot:
  ```
  dc exec traceroot python scripts/pilot_snapshot.py /data/traceroot.sqlite3 /data/traceroot_snap_<UTC>.sqlite3
  dc cp traceroot:/data/traceroot_snap_<UTC>.sqlite3 ./backups/
  ```
  Retention lifecycle: delete snapshots older than **N days**, for example with `find backups -name 'traceroot_*' -mtime +N -delete`. Record N.
* **Restore.** Restore into a new file and compare `diagnosis_id` and `snapshot_hash` with the live report:
  ```
  dc exec traceroot python scripts/pilot_snapshot.py /data/traceroot_snap_<UTC>.sqlite3 /data/restored.sqlite3
  dc exec traceroot python -m traceroot.cli --db /data/restored.sqlite3 report <REPO_ID> <RUN_ID> 1 --format json
  ```
* **Restart.** Run `dc restart traceroot worker`. The tester then retrieves the cited case 2 report again. This is a decision-gate item.
* **Evidence deletion.**
  1. Take an `evidence_version_id` from the case 2 record and delete it. The command also runs `VACUUM`:
     ```
     dc exec traceroot python -m traceroot.cli delete-evidence <EVIDENCE_ID> --reason PRIVACY_REQUEST
     ```
  2. The span API should now return `availability: DELETED`.
  3. Check the active database and the backups:
     ```
     dc exec worker python scripts/phase2_record.py check-deletion --db /data/traceroot.sqlite3 <EVIDENCE_ID> --backup /data/traceroot_snap_<UTC>.sqlite3
     ```
     Pre-deletion backups are listed until they are pruned. Re-run the check after the last one ages out. It should report `deleted_everywhere: true`.

## 8. Independent reviewer checks

* Ten sanitized case records exist (11 files, because case 4 has two). Each has `verdict.overall = PASS`, or a written explanation for the revocation case.
* Every `github.checks` value is true. There are no `missing_from_store` or `unexpected_in_store` jobs. `report_identity_match` holds.
* Every citation has `same_attempt`, `same_job`, `canonical_hash_verified` and `span_retrievable` true. No citation points at another attempt or repository.
* There is no log text, token, webhook secret or key material in the records or the delivery screenshots. `redaction_findings` is reviewed.
* Negative security cases (local tests plus staging):
  * a bad signature returns 401;
  * another repository, another workflow or a wrong installation queues nothing;
  * after revocation, API reads return 404 and no fetch happens;
  * the redirect download carries no `Authorization` header (`test_github.py`).
* Retries were bounded: case 9 shows exactly one retry, and no item is left `IN_PROGRESS` with an expired lease (`alert_check` `stuck_leases = 0`).
* The restore and restart checks returned the same report and hash. The deletion check matches the documented backup lifecycle.
* Where GitHub metadata differed from the fixture assumptions (READINESS "Remaining gaps" item 5), the contract was updated and the affected cases were re-run.
