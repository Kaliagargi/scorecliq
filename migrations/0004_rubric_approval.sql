-- Stage 03 · rubric approval schema
-- Immutable hash-addressed rubric revisions and transactional audit log.

CREATE TABLE IF NOT EXISTS rubric_revisions (
    rubric_revision_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    exam_id TEXT NOT NULL,
    exam_revision_id TEXT REFERENCES exam_revisions(exam_revision_id),
    version INTEGER NOT NULL CHECK (version >= 1),
    state TEXT NOT NULL CHECK (state IN ('draft', 'approved', 'superseded')),
    rubric_hash TEXT NOT NULL,
    total_half_marks INTEGER NOT NULL CHECK (total_half_marks >= 0),
    rubric_json JSONB NOT NULL,
    resolution_history_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    approved_by TEXT,
    approved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, exam_id, version)
);

CREATE TABLE IF NOT EXISTS audit_entries (
    audit_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    action TEXT NOT NULL,
    details_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_entries_entity
    ON audit_entries (centre_id, entity_type, entity_id);

INSERT INTO schema_migrations (version, description)
VALUES ('0004_rubric_approval', 'Rubric approval: rubric_revisions, audit_entries')
ON CONFLICT (version) DO NOTHING;
