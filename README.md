# TraceRoot planning documents

Current build progress and remaining work: [implementation status](IMPLEMENTATION_STATUS.md).

## Local P0 prototype

The implementation is a standard-library Python 3.12 local service prototype. It can ingest a fixture or collect an attempt through the GitHub Actions REST API with a supplied short-lived installation token. It verifies webhook HMAC signatures, deduplicates delivery, queues collection durably in SQLite, applies a limited pattern redactor before storing log text, and publishes an evidence-linked deterministic report. The redactor is **not qualified for real secrets**. The system has no user-authenticated private report API, baseline selection, or causal verification yet.

```powershell
python -m traceroot.cli --db traceroot-current-demo.sqlite3 ingest-fixture fixtures/failed-attempt.json
python -m traceroot.cli --db traceroot-current-demo.sqlite3 report 42 9001 1
python -m unittest discover -s tests -v
```

The SQLite file is local prototype state and is ignored by Git. Re-ingesting identical input returns the same report; conflicting evidence for the same attempt is rejected until analysis revisions are implemented. The next engineering step is live qualification of GitHub collection and durable recovery under the [Pipeline](docs/02-pipeline.md) and [Evidence](docs/03-evidence.md) contracts.

The `compare-fixture` command evaluates the conservative push/same-branch baseline policy with `fixtures/baseline-push.json`. It is not yet wired to GitHub history or published reports.

`delete-evidence EVIDENCE_ID --reason PRIVACY_REQUEST` removes locally stored evidence text, marks its citations unavailable, and scrubs affected report observations. This is a local prototype operation; a production deletion workflow must also cover backups, indexes, provider copies, and audit retention.

For a controlled GitHub pilot, configure `TRACEROOT_GITHUB_APP_ID`, `TRACEROOT_GITHUB_INSTALLATION_ID`, `TRACEROOT_GITHUB_PRIVATE_KEY_PATH`, and `TRACEROOT_WEBHOOK_SECRET` in the process environment. The app rotates installation tokens in memory. For local experiments, `TRACEROOT_GITHUB_TOKEN` can supply a short-lived installation token instead. Do not put credentials in fixtures or command arguments. Then run:

```powershell
python -m traceroot.cli --db traceroot.sqlite3 serve-webhooks
python -m traceroot.cli --db traceroot.sqlite3 work-loop
python -m traceroot.cli --db traceroot.sqlite3 collect-github OWNER REPO RUN_ID ATTEMPT
```

The webhook endpoint listens on loopback only; a separate TLS reverse proxy and GitHub App installation are required for live delivery. `collect-github` is a manual alternative to the queue. GitHub's [webhook signature](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries) and [attempt-specific jobs API](https://docs.github.com/en/rest/actions/workflow-jobs) are used. The app token is not sent to redirected log hosts. This has been tested with fakes, not a live installation.

The loopback server also offers a pilot report endpoint at `/api/v1/repositories/{repository_id}/runs/{run_id}/attempts/{attempt}/report?format=json|markdown`. It stays disabled unless `TRACEROOT_OPERATOR_TOKEN` and `TRACEROOT_ALLOWED_REPOSITORY_IDS` are configured. This single-operator access path is not the final GitHub-identity, tenant-aware API and must not be exposed as a public service.

The [GitHub App auth module](traceroot/app_auth.py) follows GitHub's [JWT](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-a-json-web-token-jwt-for-a-github-app) and [installation-token](https://docs.github.com/en/apps/creating-github-apps/authenticating-with-a-github-app/generating-an-installation-access-token-for-a-github-app) flows. It requires the `cryptography` dependency from `pyproject.toml` when App credentials are used.

Start with the [Engineering Plan v1.2](TraceRoot-Engineering-Plan-v1.2.md). It states the product hypothesis, release slices and current authority rules. The [issue register](docs/Issue-Register.md) records each design defect, contract, acceptance proof and remaining uncertainty.

Focused implementation contracts:

1. [Domain and database](docs/01-domain-database.md)
2. [Pipeline and recovery](docs/02-pipeline.md)
3. [Evidence, attribution and checkout](docs/03-evidence.md)
4. [Baseline and comparison](docs/04-comparison.md)
5. [Diagnosis and verification](docs/05-diagnosis.md)
6. [API, authorization and threat model](docs/06-api-security.md)
7. [Evaluation](docs/07-evaluation.md)
8. [Implementation](docs/08-implementation.md)

The [v1.1 blueprint](TraceRoot-Engineering-Plan-v1.1.md) and [v1.1 review](TraceRoot-Plan-Review.md) are retained for history. No TraceRoot v1.4 architecture baseline or application code was present in this workspace on 27 November 2026. The focused contracts are design proposals; their live GitHub, database, security and evaluation acceptance tests remain open.
