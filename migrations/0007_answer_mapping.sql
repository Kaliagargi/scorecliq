-- Stage 06 · answer mapping, PaddleOCR checkpoints, and downstream invalidation tables

CREATE TABLE IF NOT EXISTS ocr_checkpoints (
    checkpoint_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    content_sha256 TEXT NOT NULL,
    page_number INTEGER NOT NULL CHECK (page_number >= 1),
    render_profile TEXT NOT NULL,
    ocr_version TEXT NOT NULL,
    blob_key TEXT NOT NULL,
    line_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, content_sha256, page_number, render_profile, ocr_version)
);

CREATE TABLE IF NOT EXISTS answer_map_revisions (
    map_revision_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE CASCADE,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    script_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    is_current BOOLEAN NOT NULL DEFAULT TRUE,
    map_json JSONB NOT NULL,
    evidence_blob_key TEXT,
    override_history_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, script_revision_id, version)
);

CREATE TABLE IF NOT EXISTS question_evaluations (
    eval_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    question_id TEXT NOT NULL,
    choice_group_id TEXT,
    awarded_half_marks INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL CHECK (state IN ('draft', 'needs_review', 'approved', 'invalidated')),
    invalidated_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, script_revision_id, question_id)
);

CREATE TABLE IF NOT EXISTS score_approvals (
    approval_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    score_revision TEXT NOT NULL,
    total_half_marks INTEGER NOT NULL DEFAULT 0,
    valid BOOLEAN NOT NULL DEFAULT TRUE,
    invalidated_at TIMESTAMPTZ,
    approved_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS feedback_revisions (
    feedback_revision_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    score_revision TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    valid BOOLEAN NOT NULL DEFAULT TRUE,
    invalidated_at TIMESTAMPTZ,
    feedback_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS feedback_approvals (
    approval_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    score_revision TEXT NOT NULL,
    feedback_revision_id TEXT NOT NULL REFERENCES feedback_revisions(feedback_revision_id) ON DELETE CASCADE,
    valid BOOLEAN NOT NULL DEFAULT TRUE,
    invalidated_at TIMESTAMPTZ,
    approved_by TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO schema_migrations (version, description)
VALUES ('0007_answer_mapping', 'Answer mapping, OCR checkpoints, and atomic override invalidation')
ON CONFLICT (version) DO NOTHING;
