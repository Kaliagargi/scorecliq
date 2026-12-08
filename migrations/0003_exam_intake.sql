-- Stage 02 · exam intake schema
-- Immutable registered documents, rendered pages, and draft/approved exam revisions.

CREATE TABLE IF NOT EXISTS documents (
    document_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('paper', 'key', 'textbook', 'script')),
    sha256 TEXT NOT NULL,
    byte_size BIGINT NOT NULL CHECK (byte_size > 0),
    page_count INTEGER NOT NULL CHECK (page_count >= 1),
    blob_key TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, sha256, kind)
);

CREATE TABLE IF NOT EXISTS rendered_pages (
    page_id TEXT PRIMARY KEY,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    centre_id TEXT NOT NULL,
    page_number INTEGER NOT NULL CHECK (page_number >= 1),
    render_profile TEXT NOT NULL,
    page_sha256 TEXT NOT NULL,
    thumbnail_sha256 TEXT NOT NULL,
    page_blob_key TEXT NOT NULL,
    thumbnail_blob_key TEXT NOT NULL,
    width_px INTEGER NOT NULL CHECK (width_px > 0),
    height_px INTEGER NOT NULL CHECK (height_px > 0),
    rotation_deg INTEGER NOT NULL,
    transform_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (document_id, render_profile, page_number)
);

CREATE TABLE IF NOT EXISTS exam_revisions (
    exam_revision_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    exam_id TEXT NOT NULL,
    revision_number INTEGER NOT NULL CHECK (revision_number >= 1),
    state TEXT NOT NULL CHECK (state IN ('draft', 'approved', 'superseded')),
    paper_document_id TEXT NOT NULL REFERENCES documents(document_id),
    key_document_id TEXT REFERENCES documents(document_id),
    advertised_total_half_marks INTEGER,
    computed_total_half_marks INTEGER NOT NULL,
    structure_json JSONB NOT NULL,
    key_mapping_json JSONB,
    issues_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, exam_id, revision_number)
);

INSERT INTO schema_migrations (version, description)
VALUES ('0003_exam_intake', 'Exam intake: documents, rendered_pages, exam_revisions')
ON CONFLICT (version) DO NOTHING;
