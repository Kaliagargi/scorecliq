-- Stage 09 · tutor review and feedback schema
-- Persists review decisions, per-score-revision criterion decisions, frozen score snapshots,
-- and enforces unique feedback revision numbering per score snapshot.

CREATE TABLE IF NOT EXISTS review_decisions (
    decision_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE CASCADE,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    review_item_id TEXT REFERENCES review_items(review_item_id) ON DELETE SET NULL,
    score_revision TEXT NOT NULL DEFAULT 'draft',
    question_id TEXT NOT NULL DEFAULT '',
    criterion_id TEXT NOT NULL DEFAULT '',
    decision_type TEXT NOT NULL CHECK (
        decision_type IN (
            'mark_update',
            'dismiss',
            'confirm_blank',
            'mapping_override',
            'request_rescan',
            'resolve_identity'
        )
    ),
    awarded_half_marks INTEGER,
    expected_version INTEGER NOT NULL CHECK (expected_version >= 1),
    new_version INTEGER NOT NULL CHECK (new_version >= 1),
    actor_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    details_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS criterion_decisions (
    criterion_decision_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    score_revision TEXT NOT NULL,
    question_id TEXT NOT NULL,
    criterion_id TEXT NOT NULL,
    awarded_half_marks INTEGER NOT NULL CHECK (awarded_half_marks >= 0),
    max_half_marks INTEGER NOT NULL CHECK (max_half_marks >= 0),
    actor_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, score_revision, criterion_id)
);

CREATE TABLE IF NOT EXISTS score_snapshots (
    score_revision TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE CASCADE,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    rubric_revision_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    is_current BOOLEAN NOT NULL DEFAULT TRUE,
    total_half_marks INTEGER NOT NULL CHECK (total_half_marks >= 0),
    max_half_marks INTEGER NOT NULL CHECK (max_half_marks >= 0),
    question_scores_json JSONB NOT NULL,
    criterion_scores_json JSONB NOT NULL,
    rubric_snapshot_json JSONB NOT NULL,
    approved_by TEXT NOT NULL,
    approval_id TEXT NOT NULL REFERENCES score_approvals(approval_id) ON DELETE CASCADE,
    valid BOOLEAN NOT NULL DEFAULT TRUE,
    invalidated_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, script_revision_id, version)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_feedback_revisions_version
    ON feedback_revisions (centre_id, script_revision_id, score_revision, version);

INSERT INTO schema_migrations (version, description)
VALUES ('0011_review_and_feedback', 'Tutor review & feedback: review_decisions, criterion_decisions, score_snapshots')
ON CONFLICT (version) DO NOTHING;
