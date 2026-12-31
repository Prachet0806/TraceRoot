# TraceRoot

A CI failure analyzer that won't say “root cause” until the evidence supports
it: claims cite log spans, confounds are listed, and the strongest verdict
stays disabled until a counterexample corpus clears it.

From [`fixtures/failed-typecheck.json`](fixtures/failed-typecheck.json), rendered by
`python -m traceroot.cli report 42 9002 1` after ingestion (evidence IDs shortened;
they are generated on ingestion):

> **TraceRoot report: run 9002 attempt 1**
>
> Disposition: **SUPPORTED_WITH_LIMITATIONS**
>
> **Observed failures: typecheck**
>
> - return-value: src/api.py:12: error: Incompatible return value type (got "str", expected "int") (evidence dc75dffd, lines 5-5)
> - name-defined: src/api.py:30: error: Name "retries" is not defined (evidence dc75dffd, lines 6-6)
>
> **Claims**
>
> - [CAUSAL / SUPPORTED_WITH_LIMITATIONS] mypy reported 2 errors, starting with src/api.py:12: error: Incompatible return value type (got "str", expected "int") (immediate failure mechanism)
>   - Job 1002, evidence dc75dffd, lines 1-1, 5-7 and 8-8
>
> **Limits**
>
> - Fixture input is not authenticated GitHub data.
> - Passing-run comparison and change attribution were not performed.

The claim says why the step failed, not which change caused it. When the log does
not settle that, the report says `INCONCLUSIVE` and lists only what it observed;
[`fixtures/failed-attempt.json`](fixtures/failed-attempt.json) is an example.

## What it can diagnose

TraceRoot covers common Python, TypeScript and JavaScript CI failures:

| Kind | Tools and messages |
| --- | --- |
| Type checks | mypy, Pyright, TypeScript (`tsc`) |
| Linters | Ruff, ESLint, oxlint, pylint, zizmor |
| Hooks | pre-commit hooks that failed or changed files |
| Tests | pytest, Jest, Vitest |
| Coverage | coverage.py, pytest-cov, Jest and Vitest minimums |
| Docs | Sphinx warnings treated as errors, linkcheck |
| Dependencies | Dependabot updates with no installable fix, `npm audit` thresholds |
| Builds | Python packages that fail to build, missing C headers |
| Other | uncaught Python and JavaScript exceptions, Git, download and network errors, a check's own error message |

Being listed is not a promise of an answer: it stays `INCONCLUSIVE` when a log is
ambiguous, cut off or in an unfamiliar layout.

Not supported: Go, Rust, GCC/Clang compile errors, and every other ecosystem.
npm and pip install failures, such as dependency conflicts, are listed as
observations but not diagnosed. See
[CI log format coverage](docs/LOG_FORMAT_COVERAGE.md) for the observed formats.

## Accuracy so far

There is no release-grade accuracy result yet. The labelled set of real runs with
independent reviewers is still pending. In the latest informal check, on 32 public
runs the rules had not seen, 11 answers were right, 3 partly right and none wrong;
18 runs got no answer, and 15 of those had a cause it missed. The sample is small, and
the AI assistant that wrote the rules also labelled and scored it, unblinded. See
[Evaluation](docs/07-evaluation.md#informal-checks).

## Status

TraceRoot produces evidence-linked reports for failed GitHub Actions attempts. The
current target is a **locally runnable v1.2 pilot**. Start with the
[pilot runbook](docs/LOCAL_PILOT.md), then see the
[implementation status](IMPLEMENTATION_STATUS.md) and
[CI log format coverage](docs/LOG_FORMAT_COVERAGE.md). The
[E0 benchmark runbook](docs/E0_RUNBOOK.md) and
[pilot study protocol](docs/PILOT_STUDY.md) describe the evaluation workflow.

## Local pilot

The Python 3.12 service ingests fixtures or collects a GitHub attempt with a
supplied installation token. It verifies webhook signatures, deduplicates
delivery, queues collection in SQLite, redacts stored text, and publishes
deterministic JSON/Markdown reports. The code also includes an authenticated
report API, conservative push/same-branch comparison, revision snapshots,
job-evidence submission, and per-repository evidence retention. These paths have local
fixture tests, but the redactor and external integrations are **not qualified
for real private CI data**.

```powershell
python -m traceroot.cli --db traceroot-current-demo.sqlite3 ingest-fixture fixtures/failed-attempt.json
python -m traceroot.cli --db traceroot-current-demo.sqlite3 report 42 9001 1
python -m unittest discover -s tests -v
```

The SQLite file is ignored by Git. Re-ingesting identical input is idempotent;
conflicting log replay is rejected. Comparison results use explicit analysis
revisions. The
three-family evaluation fixture is exploratory and cannot establish product
value or release safety.

The `compare-fixture` command exercises the push/same-branch policy with
`fixtures/baseline-push.json`; `run-comparison` persists a comparison for
stored attempts and `publish-revision` publishes its report revision.
`run-comparison` can only select a passing run when the repository is registered,
GitHub credentials are configured (it checks commit order through the API), and
both jobs submitted a checkout attestation.

`delete-evidence EVIDENCE_ID --reason PRIVACY_REQUEST` removes local evidence
text and invalidates its derivatives. A production deletion workflow must also
cover backups, indexes, provider copies, and audit retention. The worker deletes
evidence older than each repository's `retention_days` (90 by default, see
`set-policy`) when it starts and once a day.

For a controlled GitHub pilot, configure `TRACEROOT_GITHUB_APP_ID`, `TRACEROOT_GITHUB_INSTALLATION_ID`, `TRACEROOT_GITHUB_PRIVATE_KEY_PATH`, and `TRACEROOT_WEBHOOK_SECRET` in the process environment. The app rotates installation tokens in memory. For local experiments, `TRACEROOT_GITHUB_TOKEN` can supply a short-lived installation token instead. Do not put credentials in fixtures or command arguments. Then run:

```powershell
python -m traceroot.cli --db traceroot.sqlite3 serve-webhooks
python -m traceroot.cli --db traceroot.sqlite3 work-loop
python -m traceroot.cli --db traceroot.sqlite3 collect-github OWNER REPO RUN_ID ATTEMPT
```

The host process listens on loopback by default. Docker Compose binds the
container to `127.0.0.1:8080` on the host. A TLS endpoint and GitHub App
installation are required for live delivery. `collect-github` is a manual
alternative to the queue. The GitHub client has fake-transport tests, not a
live installation qualification.

The loopback server offers a legacy operator report endpoint at
`/api/v1/repositories/{repository_id}/runs/{run_id}/attempts/{attempt}/report?format=json|markdown`.
It stays disabled unless `TRACEROOT_OPERATOR_TOKEN` and
`TRACEROOT_ALLOWED_REPOSITORY_IDS` are configured. The v1 API also supports
short-lived user tokens and repository roles; its OAuth exchange has local fake
tests but no hosted qualification.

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

The v1.4 architecture baseline referenced by the design review is not present in this workspace. The focused contracts describe current semantics; implementation and qualification progress is tracked in [status](IMPLEMENTATION_STATUS.md).
