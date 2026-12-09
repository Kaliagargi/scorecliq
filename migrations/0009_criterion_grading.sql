-- Stage 07 · criterion grading schema
-- Persists per-criterion drafts and deterministic script score drafts pinned to rubric_revision_id.

CREATE TABLE IF NOT EXISTS criterion_drafts (
    draft_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    rubric_revision_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    criterion_id TEXT NOT NULL,
    evidence_hash TEXT NOT NULL,
    criterion_hash TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('scored', 'pending', 'needs_review')),
    awarded_half_marks INTEGER,
    method TEXT NOT NULL,
    evidence_region_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    rationale TEXT NOT NULL DEFAULT '',
    review_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, script_revision_id, rubric_revision_id, criterion_id)
);

CREATE TABLE IF NOT EXISTS score_drafts (
    score_draft_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE CASCADE,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    rubric_revision_id TEXT NOT NULL,
    total_half_marks INTEGER NOT NULL CHECK (total_half_marks >= 0),
    max_half_marks INTEGER NOT NULL CHECK (max_half_marks >= 0),
    provisional BOOLEAN NOT NULL DEFAULT FALSE,
    unresolved_question_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    question_scores_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, script_revision_id, rubric_revision_id)
);

INSERT INTO schema_migrations (version, description)
VALUES ('0009_criterion_grading', 'Criterion grading: criterion_drafts, score_drafts')
ON CONFLICT (version) DO NOTHING;
