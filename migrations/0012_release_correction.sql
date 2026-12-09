-- Stage 10 · release and correction schema
-- Persists immutable report revisions, release receipts, idempotent unique deliveries, and release amendments.

CREATE TABLE IF NOT EXISTS report_revisions (
    report_revision_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE CASCADE,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    score_revision TEXT NOT NULL REFERENCES score_snapshots(score_revision),
    feedback_revision_id TEXT NOT NULL REFERENCES feedback_revisions(feedback_revision_id),
    recipient_ref TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    is_current BOOLEAN NOT NULL DEFAULT TRUE,
    is_amended BOOLEAN NOT NULL DEFAULT FALSE,
    supersedes_report_revision_id TEXT REFERENCES report_revisions(report_revision_id),
    report_hash TEXT NOT NULL,
    report_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, script_revision_id, score_revision, feedback_revision_id),
    UNIQUE (centre_id, script_revision_id, version)
);

CREATE TABLE IF NOT EXISTS release_receipts (
    release_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE CASCADE,
    request_key TEXT NOT NULL,
    selection_hash TEXT NOT NULL,
    selected_report_ids_json JSONB NOT NULL,
    destination TEXT NOT NULL,
    late_delivery BOOLEAN NOT NULL DEFAULT FALSE,
    released_by TEXT NOT NULL,
    receipt_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, request_key)
);

CREATE TABLE IF NOT EXISTS delivery_records (
    delivery_id TEXT PRIMARY KEY,
    release_id TEXT NOT NULL REFERENCES release_receipts(release_id) ON DELETE CASCADE,
    centre_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE CASCADE,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    report_revision_id TEXT NOT NULL REFERENCES report_revisions(report_revision_id),
    recipient_ref TEXT NOT NULL,
    destination TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'confirmed', 'uncertain', 'failed')),
    attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    blob_key TEXT,
    external_ref TEXT,
    error_detail TEXT,
    snapshot_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, report_revision_id, recipient_ref)
);

CREATE TABLE IF NOT EXISTS release_amendments (
    amendment_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE CASCADE,
    prior_release_id TEXT REFERENCES release_receipts(release_id),
    prior_report_revision_id TEXT NOT NULL REFERENCES report_revisions(report_revision_id),
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    correction_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    amended_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO schema_migrations (version, description)
VALUES ('0012_release_correction', 'Release & correction: report_revisions, release_receipts, delivery_records, release_amendments')
ON CONFLICT (version) DO NOTHING;
