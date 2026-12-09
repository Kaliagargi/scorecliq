-- Stage 05 · script intake schema
-- Centre roster, batches, versioned script revisions with active batch/student uniqueness.

CREATE TABLE IF NOT EXISTS roster_members (
    roster_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    student_ref TEXT NOT NULL,
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, student_ref)
);

CREATE TABLE IF NOT EXISTS batches (
    batch_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    exam_id TEXT NOT NULL,
    exam_revision_id TEXT REFERENCES exam_revisions(exam_revision_id),
    state TEXT NOT NULL CHECK (
        state IN ('received', 'processing', 'needs_review', 'approved', 'partially_released', 'released')
    ),
    request_key TEXT,
    manifest_sha256 TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, batch_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_batches_centre_request_key
    ON batches (centre_id, request_key)
    WHERE request_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS script_revisions (
    script_revision_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE CASCADE,
    script_id TEXT NOT NULL,
    student_ref TEXT NOT NULL,
    revision_number INTEGER NOT NULL CHECK (revision_number >= 1),
    is_current BOOLEAN NOT NULL DEFAULT TRUE,
    state TEXT NOT NULL CHECK (
        state IN ('received', 'processing', 'needs_review', 'approved', 'released', 'superseded')
    ),
    document_id TEXT NOT NULL REFERENCES documents(document_id),
    content_sha256 TEXT NOT NULL,
    page_count INTEGER NOT NULL CHECK (page_count >= 1),
    expected_pages INTEGER,
    binding_status TEXT NOT NULL CHECK (
        binding_status IN ('valid', 'blocked', 'held_identity_conflict')
    ),
    blocks_release BOOLEAN NOT NULL DEFAULT FALSE,
    invalidated_at TIMESTAMPTZ,
    page_qualities_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    binding_decision_json JSONB NOT NULL,
    issues_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, batch_id, script_id, revision_number)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_script_revisions_active_student
    ON script_revisions (centre_id, batch_id, student_ref)
    WHERE is_current = TRUE;

INSERT INTO schema_migrations (version, description)
VALUES ('0006_script_intake', 'Script intake: roster_members, batches, script_revisions')
ON CONFLICT (version) DO NOTHING;
