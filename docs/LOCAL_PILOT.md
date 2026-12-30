# Local v1.2 pilot runbook

This runbook exercises TraceRoot with local fixture data. It does not qualify
the service for private production CI data or external users.

## Supported Phase 1 workflow

The pilot accepts completed `workflow_run` deliveries from registered active
repositories only when the numeric `workflow_id` is in
`TRACEROOT_ALLOWED_WORKFLOW_IDS`. An empty or malformed allowlist fails closed.
Webhook intake, reconciliation and manual collection share this gate; workers
re-fetch the attempt and verify its workflow ID. The report parser recognizes
the Python, TypeScript, and JavaScript formats listed in
[CI log observation coverage](LOG_FORMAT_COVERAGE.md). Unknown formats produce
an inconclusive report.

Local unauthenticated fixtures may omit workflow metadata; live GitHub
collection cannot. Phase 1 does not claim checkout identity, job-level JUnit
origin, change causality or PR baseline eligibility. The controlled Phase 2
repository should use one reviewed push workflow on a protected branch.

## Python route

Use Python 3.12 from the repository root:

```powershell
python -m unittest discover -s tests -v
python -m traceroot.cli --db pilot.sqlite3 ingest-fixture fixtures/failed-attempt.json
python -m traceroot.cli --db pilot.sqlite3 report 42 9001 1
python -m traceroot.cli run-eval fixtures/eval_corpus.json
```

The report should include cited observations. The evaluation has three incident
families and must print `"exploratory_only": true`. These fixture commands
run from the source tree without package installation. GitHub App private-key
authentication requires `cryptography`; install the package with
`python -m pip install -e .` in a Python 3.12 environment that has pip before
using that route.

For an isolated container check covering image build, health, fixture ingestion, report
retrieval, restart and backup restore, run `python scripts/pilot_smoke.py` while
Docker is running. It creates a unique Compose project and removes only that
project and its volume after the check.

## Docker Compose route

Copy `.env.example` to `.env`, replace the webhook and operator placeholders
with unique random values, and keep `.env` local. Docker Desktop must be running.

```powershell
Copy-Item .env.example .env
docker compose up --build -d
Invoke-RestMethod http://127.0.0.1:8080/healthz
docker compose exec traceroot python -m traceroot.cli ingest-fixture /app/fixtures/failed-attempt.json
docker compose exec traceroot python -m traceroot.cli report 42 9001 1
```

The image uses `/data/traceroot.sqlite3` by default, and the named volume keeps
that database across container restarts. `docker compose down` stops the API
without deleting the database. The host port is bound to loopback. The
container's non-loopback bind requires `TRACEROOT_ALLOW_CONTAINER_BIND=1`,
which Compose sets explicitly.

## Optional controlled GitHub collection

Put a short-lived GitHub App installation token in `TRACEROOT_GITHUB_TOKEN` in
the local `.env`. Set `TRACEROOT_ALLOWED_WORKFLOW_IDS` to the numeric IDs of
the reviewed workflows (comma separated); live intake and reconciliation
ignore workflows outside this list. Start the optional worker with
`docker compose --profile github up -d worker`. Use a controlled repository and
the `collect-github OWNER REPO RUN_ID ATTEMPT` CLI command for manual collection.
The worker processes webhook and reconciliation queue items only when a trusted
delivery path is configured. The Compose endpoint is loopback-only, so GitHub
cannot deliver webhooks to it directly.

The app-key flow reads `TRACEROOT_GITHUB_APP_ID`,
`TRACEROOT_GITHUB_INSTALLATION_ID`, and
`TRACEROOT_GITHUB_PRIVATE_KEY_PATH` from a host process. The Compose worker
profile in `docker-compose.yml` uses the supplied token. For staging, the
`docker-compose.staging.yml` overlay mounts the App private key as a Compose
secret and adds a TLS proxy; see [the Phase 2 owner checklist](phase2/OWNER_CHECKLIST.md).

## Local authenticated API bootstrap

`register-repo` returns a repository UUID. `grant-role` assigns a GitHub user
ID to that UUID. `create-token` generates a random bearer token, stores only its
hash, and prints the token once. Keep the printed token private.

```powershell
python -m traceroot.cli --db pilot.sqlite3 register-repo 42 OWNER REPO
python -m traceroot.cli --db pilot.sqlite3 grant-role 123 REPOSITORY_UUID READER
python -m traceroot.cli --db pilot.sqlite3 create-token 123
```

Send `Authorization: Bearer TOKEN` to `GET /api/v1/repositories` or a report
route. The API returns neutral 404s for repositories without a role.

## Qualification still required

The local checks do not prove GitHub App installation and revocation, live OIDC
job attribution, provider redaction and retention, hosted tenant isolation,
backup restore and deletion, or product value on a labelled held-out corpus.
The [implementation status](../IMPLEMENTATION_STATUS.md) and
[evaluation protocol](07-evaluation.md) own those gates.

The [Phase 2 collection plan](PHASE2_LIVE_COLLECTION_PLAN.md) defines the
controlled live GitHub proof.
