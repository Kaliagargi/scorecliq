-- Stage 11 · API and worker integration schema
-- Logical stage job queue with atomic leases, attempt history, and scoped batch purge receipts.

CREATE TABLE IF NOT EXISTS stage_jobs (
    job_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    batch_id TEXT,
    exam_id TEXT,
    stage TEXT NOT NULL,
    logical_key TEXT NOT NULL,
    input_revision_json JSONB NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('queued', 'leased', 'succeeded', 'retry_wait', 'failed_permanent', 'manual_intervention')
    ),
    worker_id TEXT,
    lease_token TEXT,
    lease_until TIMESTAMPTZ,
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts >= 1),
    last_error_kind TEXT,
    last_error_detail TEXT,
    output_pointer_json JSONB,
    committed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, logical_key)
);

CREATE INDEX IF NOT EXISTS idx_stage_jobs_claim
    ON stage_jobs (status, lease_until, created_at);

CREATE TABLE IF NOT EXISTS job_attempts (
    attempt_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES stage_jobs(job_id) ON DELETE CASCADE,
    centre_id TEXT NOT NULL,
    worker_id TEXT NOT NULL,
    lease_token TEXT NOT NULL,
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    status TEXT NOT NULL CHECK (
        status IN ('running', 'succeeded', 'retryable_error', 'invalid_content', 'expired_lease')
    ),
    error_detail TEXT,
    started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS batch_deletions (
    deletion_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    retention_policy_json JSONB NOT NULL,
    deleted_counts_json JSONB NOT NULL,
    backup_expiry_note TEXT NOT NULL,
    purged_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO schema_migrations (version, description)
VALUES ('0013_api_and_worker', 'API and worker integration: stage_jobs, job_attempts, batch_deletions')
ON CONFLICT (version) DO NOTHING;
