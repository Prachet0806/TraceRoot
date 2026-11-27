# 06 — API, authorization and threat model

**Status:** Minimal P0/P1 surface specified. Authentication provider, OIDC delivery and deployment-specific retention controls require integration review.

## Assets and trust boundaries

Protected assets are private repository metadata, redacted evidence, original transient bytes, installation tokens, model requests, reports and issue history. External actors include GitHub webhook senders, authenticated users, fork contributors, arbitrary CI code, model providers and storage operators. Trust boundaries are webhook → API, GitHub API/artifact → collector, job OIDC submission → API, user → read/write API, evidence → model, database → object storage, and report data → Markdown/HTML renderer.

| Threat | Boundary and required control | Negative acceptance case |
|---|---|---|
| Forged webhook | Verify signature before parsing/storing; deduplicate delivery ID | Bad signature creates no run/job |
| Malicious log or model instruction | Treat content as data; fixed tool allowlist, bounded typed arguments and server authorization | Log text requesting broader tool access has no effect |
| Hostile XML/archive | Transient bounded decoder, no XML external entities/network, no traversal/symlinks, decompression limits | Zip bomb/XXE quarantined |
| Forged report manifest/receipt | OIDC job binding for direct submission; artifact manifest remains untrusted | Cross-job/attempt claim rejected or un-attributed |
| Cross-tenant read/ID probing | App authorization plus tenant-scoped DB constraints/RLS where tested; tenant-neutral 404 | Foreign opaque ID never returns metadata |
| Revoked installation | Check current installation state before every fetch; invalidate queued work and access cache | Revoke during retry prevents fetch |
| Private data to model | Admin opt-in, gateway policy, redacted-only inputs, provider retention record | Retry/tool call cannot bypass opt-out |
| Hostile report markup | Escape Markdown/HTML, disable raw HTML, validate links | Script/link injection renders as inert text |
| Deleted source evidence | Purge derivatives and cached reports; invalidate snapshots/memory | Old citation cannot fetch deleted bytes |
| Privileged follow-up workflow | Defer from MVP; trusted default-branch workflow, minimal permissions, no upstream checkout/artifact execution | Fork-controlled workflow cannot obtain broader report scope |

RLS is defense in depth. It does not replace application authorization. Use stable numeric GitHub identity association; email and account login are display fields. A service installation token grants the collector access, not each user. Background jobs use repository-scoped service authority and recheck installation validity. Private API access uses a short-lived authorization cache that is invalidated on membership/installation events and fails closed when refresh fails.

## Roles

| Action | Reader | Maintainer | Tenant admin |
|---|---:|---:|---:|
| List/read authorized reports and redacted evidence | Yes | Yes | Yes |
| Request bounded analysis retry and submit feedback | No | Yes | Yes |
| Enable repository, backfill, review Issue candidate | No | Yes | Yes |
| Change retention or model-processing policy | No | No | Yes |
| Disconnect installation locally | No | No | Yes |

Role checks apply to mutations and reads. A GitHub repository-access check remains required for private repository content even when the user belongs to a tenant. Feedback is a human assertion, not evidence-strength promotion.

## Minimal API

All resources use opaque IDs. `GET` is read-only. `POST` that schedules work requires `Idempotency-Key`; same key and body returns the same operation, a different body returns `IDEMPOTENCY_CONFLICT`. Async requests return `202` with operation ID, state URI and `Retry-After`; completion is read from `GET /api/v1/attempts/{id}`. Pagination uses `limit` (maximum 100), opaque `cursor`, stable `(created_at,id)` order, and `next_cursor`. Invalid or expired cursors return `INVALID_CURSOR`, not a silently restarted page.

| Method and route | Role | Result |
|---|---|---|
| `GET /api/v1/repositories` | Reader | Authorized repository page |
| `GET /api/v1/repositories/{id}/runs` | Reader | Run page with filters `workflow_id`, `from`, `to`, `conclusion` |
| `GET /api/v1/runs/{id}/attempts` | Reader | Attempt page, newest attempt first |
| `GET /api/v1/attempts/{id}` | Reader | Execution facts and latest `RunAnalysis` stage/wait/outcome |
| `POST /api/v1/attempts/{id}/analyses` | Maintainer | Bounded analysis request or existing operation ID |
| `POST /api/v1/job-evidence` | OIDC-authenticated CI job | Bounded report bytes or metadata-only checkout attestation, bound to token job/attempt |
| `GET /api/v1/attempts/{id}/groups` | Reader | Current group page and lineage pointers |
| `GET /api/v1/groups/{id}/diagnoses` | Reader | Immutable revision page |
| `GET /api/v1/diagnoses/{id}` | Reader | Diagnosis plus snapshot ID and citation statuses |
| `GET /api/v1/evidence/{id}/spans/{span_id}` | Reader | Authorized redacted span or typed unavailable status |
| `GET /api/v1/attempts/{id}/report` | Reader | Latest published JSON/Markdown representation with explicit revision |
| `POST /api/v1/diagnoses/{id}/feedback` | Maintainer | Append-only feedback ID |

Example attempt response (fields are contractual; identifiers/times shown schematically):

```json
{"attempt_id":"uuid","github_run_id":123,"attempt_number":2,"execution_status":"completed","analysis":{"analysis_id":"uuid","revision":1,"stage":"COMPARING","wait_reason":"BASELINE_EVIDENCE","outcome":null,"updated_at":"ISO-8601"},"evidence_status":"PARTIAL"}
```

Contract shapes for the other P0/P1 endpoints:

| Operation | Request | Success response |
|---|---|---|
| Analysis request | `POST` body `{ "analysis_profile": "DETERMINISTIC", "reason": "MANUAL_REQUEST" }`; idempotency header | `202 { "operation_id": "uuid", "analysis_id": "uuid", "status_url": "/api/v1/attempts/uuid" }` or `200` with the existing matching operation |
| Job evidence | `POST` with OIDC bearer token, idempotency header, `payload_kind=JUNIT|CHECKOUT_ATTESTATION`, bounded bytes or typed JSON | `202 { "submission_id": "uuid", "attribution": "PENDING_VALIDATION" }`; later status is stored on evidence, never trusted from request fields |
| Paged list | `?limit=1..100&cursor=opaque` plus documented filters | `200 { "items": [...], "next_cursor": "opaque-or-null" }` |
| Diagnosis detail | No body | `200` with immutable `diagnosis_id`, `revision`, `analysis_snapshot_id`, `disposition`, `verification_rule_version`, `claims[]`, `alternatives[]`, `confounds[]`, `completeness[]`, `published_at` |
| Evidence span | No body | `200 { "evidence_version_id": "uuid", "span_id": "uuid", "availability": "AVAILABLE|EXPIRED|DELETED", "text": "redacted-text-or-null", "canonical_hash": "sha256-or-null" }` |
| Feedback | `POST` body `{ "feedback_type": "CORRECT|INCORRECT|PARTIAL", "claim_id": "uuid-or-null", "comment": "bounded-string" }`; idempotency header | `201 { "feedback_id": "uuid", "created_at": "ISO-8601" }` |

Each diagnosis claim has `claim_id`, `type`, `text`, `strength`, `evidence_links[]` (`evidence_version_id`, `span_id | structured_field_locator`, `relationship`, `availability`), and `limitations[]`. The current citation availability is a response annotation; the sealed publication snapshot does not change. The server never substitutes current evidence or baseline into an old revision. A report response includes its source `analysis_snapshot_id` and `diagnosis_revision` and sets `Cache-Control` according to the repository policy; deletion invalidates caches.

Operational errors use an HTTP error with `{code,message,request_id}`. Examples: `UNAUTHENTICATED` (401), `RESOURCE_NOT_FOUND` (404, also for unauthorized private IDs), `INVALID_STATE_TRANSITION` (409), `IDEMPOTENCY_CONFLICT` (409), `RATE_LIMITED` (429), `INSTALLATION_REVOKED` (409). A legitimate no-baseline or inconclusive diagnosis is a **200 resource state**, not a 500 error. Missing/expired/deleted evidence is a typed availability result; an unauthorized evidence ID is 404.

## Optional GitHub summary delivery

This is outside P0–P3 release scope. A `workflow_run` follow-up workflow has elevated privileges relative to a preceding untrusted workflow according to [GitHub's event documentation](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows). The OIDC token's run ID identifies the **delivery** run, not the failed source run. No source-run-specific authorization is claimed. A future integration may grant a trusted allowlisted delivery workflow bounded repository-level read access to sanitized reports after numeric repository ID, workflow ref/SHA, event, installation and report sensitivity checks. If the product requires proof that a particular source run triggered delivery, add a separate, tested binding protocol; a caller-supplied run ID and OIDC alone do not provide it. Never execute upstream code or artifacts in the delivery job.

## Security release gate

Threat cases above must have executable integration/security tests. Private model processing also requires a recorded provider data-processing decision, retention/deletion limits and an admin opt-in test. The P0 local slice can use a private pilot repository, but external release is blocked until authorization, isolation, deletion, report rendering and revocation tests pass against the deployed configuration.
