-- TraceRoot v1.2 PostgreSQL initial schema
-- Enforces composite repository/tenant keys and immutable snapshot references.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS repository (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    github_repo_id BIGINT NOT NULL UNIQUE,
    owner TEXT NOT NULL,
    name TEXT NOT NULL,
    installation_id TEXT,
    installation_status TEXT NOT NULL DEFAULT 'ACTIVE'
        CHECK (installation_status IN ('ACTIVE', 'SUSPENDED', 'REVOKED')),
    retention_days INTEGER NOT NULL DEFAULT 90 CHECK (retention_days BETWEEN 1 AND 3650),
    model_opt_in BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS user_role (
    github_user_id BIGINT NOT NULL,
    repository_id UUID NOT NULL REFERENCES repository(id) ON DELETE CASCADE,
    role TEXT NOT NULL CHECK (role IN ('READER', 'MAINTAINER', 'TENANT_ADMIN')),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (github_user_id, repository_id)
);

CREATE TABLE IF NOT EXISTS api_token (
    token_hash TEXT PRIMARY KEY,
    github_user_id BIGINT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS run_attempt (
    repository_id BIGINT NOT NULL REFERENCES repository(github_repo_id),
    github_run_id BIGINT NOT NULL,
    attempt_number INTEGER NOT NULL CHECK (attempt_number > 0),
    conclusion TEXT NOT NULL,
    attempt_uuid UUID NOT NULL DEFAULT gen_random_uuid(),
    workflow_id BIGINT,
    event_type TEXT,
    branch TEXT,
    head_sha TEXT,
    completed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (repository_id, github_run_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS run_analysis (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repository_id BIGINT NOT NULL,
    github_run_id BIGINT NOT NULL,
    attempt_number INTEGER NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    stage TEXT NOT NULL CHECK (stage IN ('CREATED','COLLECTING','PARSING','GROUPING','COMPARING','VERIFYING','PUBLISHING','PUBLISHED')),
    wait_reason TEXT CHECK (wait_reason IN ('GITHUB_RATE_LIMIT','EVIDENCE_FETCH','BASELINE_EVIDENCE','MODEL_BUDGET')),
    outcome TEXT CHECK (outcome IN ('COMPLETE','PARTIAL','INCONCLUSIVE','FAILED','CANCELLED')),
    analysis_profile TEXT NOT NULL DEFAULT 'DETERMINISTIC',
    trigger_reason TEXT NOT NULL DEFAULT 'WEBHOOK',
    not_before TIMESTAMPTZ,
    deadline TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (repository_id, github_run_id, attempt_number, revision),
    FOREIGN KEY (repository_id, github_run_id, attempt_number)
        REFERENCES run_attempt(repository_id, github_run_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS job_execution (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repository_id BIGINT NOT NULL,
    github_run_id BIGINT NOT NULL,
    attempt_number INTEGER NOT NULL,
    github_job_id BIGINT NOT NULL,
    name TEXT NOT NULL,
    conclusion TEXT NOT NULL,
    workflow_id BIGINT,
    event_type TEXT,
    branch TEXT,
    job_identity TEXT,
    matrix_signature TEXT NOT NULL DEFAULT '',
    check_run_id BIGINT,
    checked_out_sha TEXT,
    checkout_status TEXT NOT NULL DEFAULT 'UNKNOWN'
        CHECK (checkout_status IN ('INSTRUMENTED_CHECKOUT','JOB_REPORTED','EVENT_SHA_ONLY','UNKNOWN')),
    runner_name TEXT,
    completed_at TIMESTAMPTZ,
    environment_json JSONB,
    UNIQUE (repository_id, github_run_id, attempt_number, github_job_id),
    UNIQUE (id, repository_id),
    FOREIGN KEY (repository_id, github_run_id, attempt_number)
        REFERENCES run_attempt(repository_id, github_run_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS evidence_version (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repository_id BIGINT NOT NULL,
    job_id UUID NOT NULL,
    canonical_redacted_text TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    redaction_version TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    source_kind TEXT NOT NULL DEFAULT 'JOB_LOG',
    availability TEXT NOT NULL DEFAULT 'AVAILABLE'
        CHECK (availability IN ('AVAILABLE','PARTIAL','MISSING','EXPIRED','DELETED','QUARANTINED','UNATTRIBUTED')),
    lineage_root UUID,
    storage_key TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (id, repository_id),
    FOREIGN KEY (job_id, repository_id) REFERENCES job_execution(id, repository_id)
);

CREATE TABLE IF NOT EXISTS evidence_span (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repository_id BIGINT NOT NULL,
    evidence_id UUID NOT NULL,
    line_start INTEGER NOT NULL CHECK (line_start > 0),
    line_end INTEGER NOT NULL CHECK (line_end >= line_start),
    content_hash TEXT NOT NULL,
    FOREIGN KEY (evidence_id, repository_id) REFERENCES evidence_version(id, repository_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS analysis_snapshot (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repository_id BIGINT NOT NULL,
    github_run_id BIGINT NOT NULL,
    attempt_number INTEGER NOT NULL,
    manifest_hash TEXT NOT NULL,
    manifest_json JSONB NOT NULL,
    seal_status TEXT NOT NULL DEFAULT 'SEALED' CHECK (seal_status = 'SEALED'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (repository_id, github_run_id, attempt_number, manifest_hash),
    UNIQUE (id, repository_id),
    FOREIGN KEY (repository_id, github_run_id, attempt_number)
        REFERENCES run_attempt(repository_id, github_run_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS diagnosis (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repository_id BIGINT NOT NULL,
    github_run_id BIGINT NOT NULL,
    attempt_number INTEGER NOT NULL,
    revision INTEGER NOT NULL CHECK (revision > 0),
    snapshot_id UUID NOT NULL,
    snapshot_hash TEXT NOT NULL,
    report_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (repository_id, github_run_id, attempt_number, revision),
    FOREIGN KEY (snapshot_id, repository_id) REFERENCES analysis_snapshot(id, repository_id),
    FOREIGN KEY (repository_id, github_run_id, attempt_number)
        REFERENCES run_attempt(repository_id, github_run_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS evidence_tombstone (
    evidence_id UUID PRIMARY KEY REFERENCES evidence_version(id),
    repository_id BIGINT NOT NULL,
    reason TEXT NOT NULL CHECK (reason IN ('RETENTION','PRIVACY_REQUEST','SECRET_EXPOSURE')),
    deleted_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS snapshot_invalidation (
    snapshot_id UUID NOT NULL,
    evidence_id UUID NOT NULL,
    repository_id BIGINT NOT NULL,
    reason TEXT NOT NULL,
    invalidated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (snapshot_id, evidence_id),
    FOREIGN KEY (snapshot_id, repository_id) REFERENCES analysis_snapshot(id, repository_id),
    FOREIGN KEY (evidence_id, repository_id) REFERENCES evidence_version(id, repository_id)
);

CREATE TABLE IF NOT EXISTS work_item (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repository_id BIGINT NOT NULL,
    github_run_id BIGINT NOT NULL,
    attempt_number INTEGER NOT NULL,
    owner TEXT NOT NULL,
    repo TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING','IN_PROGRESS','COMPLETED','FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0,
    not_before TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    lease_until TIMESTAMPTZ,
    last_error TEXT,
    command_kind TEXT NOT NULL DEFAULT 'COLLECT_ATTEMPT',
    analysis_id UUID,
    deadline TIMESTAMPTZ,
    UNIQUE (repository_id, github_run_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS audit_event (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    repository_id BIGINT NOT NULL,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    target_id TEXT NOT NULL,
    details_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO schema_migrations (version) VALUES (1) ON CONFLICT (version) DO NOTHING;
