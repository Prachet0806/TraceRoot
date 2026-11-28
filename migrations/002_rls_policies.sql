-- TraceRoot v1.2 PostgreSQL Row-Level Security (RLS) policies
-- Defense in depth on top of application-level authorization checks.
-- Session variables set per request transaction:
--   SET LOCAL app.current_user_id = '<numeric_github_user_id>';
--   SET LOCAL app.service_role = 'collector' | '';

ALTER TABLE repository ENABLE ROW LEVEL SECURITY;
ALTER TABLE repository FORCE ROW LEVEL SECURITY;

ALTER TABLE run_attempt ENABLE ROW LEVEL SECURITY;
ALTER TABLE run_attempt FORCE ROW LEVEL SECURITY;

ALTER TABLE run_analysis ENABLE ROW LEVEL SECURITY;
ALTER TABLE run_analysis FORCE ROW LEVEL SECURITY;

ALTER TABLE job_execution ENABLE ROW LEVEL SECURITY;
ALTER TABLE job_execution FORCE ROW LEVEL SECURITY;

ALTER TABLE evidence_version ENABLE ROW LEVEL SECURITY;
ALTER TABLE evidence_version FORCE ROW LEVEL SECURITY;

ALTER TABLE evidence_span ENABLE ROW LEVEL SECURITY;
ALTER TABLE evidence_span FORCE ROW LEVEL SECURITY;

ALTER TABLE analysis_snapshot ENABLE ROW LEVEL SECURITY;
ALTER TABLE analysis_snapshot FORCE ROW LEVEL SECURITY;

ALTER TABLE diagnosis ENABLE ROW LEVEL SECURITY;
ALTER TABLE diagnosis FORCE ROW LEVEL SECURITY;

ALTER TABLE audit_event ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_event FORCE ROW LEVEL SECURITY;

CREATE OR REPLACE FUNCTION traceroot_has_repo_access(target_github_repo_id BIGINT, min_rank INTEGER)
RETURNS BOOLEAN LANGUAGE SQL STABLE AS $$
    SELECT COALESCE(current_setting('app.service_role', TRUE) = 'collector', FALSE)
        OR EXISTS (
            SELECT 1
            FROM user_role u
            JOIN repository r ON r.id = u.repository_id
            WHERE r.github_repo_id = target_github_repo_id
              AND u.github_user_id = NULLIF(current_setting('app.current_user_id', TRUE), '')::BIGINT
              AND CASE u.role
                    WHEN 'TENANT_ADMIN' THEN 3
                    WHEN 'MAINTAINER' THEN 2
                    WHEN 'READER' THEN 1
                    ELSE 0
                  END >= min_rank
        );
$$;

CREATE POLICY repo_read_policy ON repository
    FOR SELECT USING (traceroot_has_repo_access(github_repo_id, 1));

CREATE POLICY repo_admin_policy ON repository
    FOR UPDATE USING (traceroot_has_repo_access(github_repo_id, 3));

CREATE POLICY run_attempt_isolation ON run_attempt
    USING (traceroot_has_repo_access(repository_id, 1));

CREATE POLICY run_analysis_isolation ON run_analysis
    USING (traceroot_has_repo_access(repository_id, 1));

CREATE POLICY job_execution_isolation ON job_execution
    USING (traceroot_has_repo_access(repository_id, 1));

CREATE POLICY evidence_version_isolation ON evidence_version
    USING (traceroot_has_repo_access(repository_id, 1));

CREATE POLICY evidence_span_isolation ON evidence_span
    USING (traceroot_has_repo_access(repository_id, 1));

CREATE POLICY analysis_snapshot_isolation ON analysis_snapshot
    USING (traceroot_has_repo_access(repository_id, 1));

CREATE POLICY diagnosis_isolation ON diagnosis
    USING (traceroot_has_repo_access(repository_id, 1));

CREATE POLICY audit_event_isolation ON audit_event
    USING (traceroot_has_repo_access(repository_id, 1));

INSERT INTO schema_migrations (version) VALUES (2) ON CONFLICT (version) DO NOTHING;
