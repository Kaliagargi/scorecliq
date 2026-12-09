-- Stage 08 · verification and routing schema
-- Persists prioritized tutor review items, second-read records, and content-free run telemetry.

CREATE TABLE IF NOT EXISTS review_items (
    review_item_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES batches(batch_id) ON DELETE CASCADE,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    rubric_revision_id TEXT,
    question_id TEXT NOT NULL DEFAULT '',
    criterion_id TEXT NOT NULL DEFAULT '',
    question_type TEXT,
    signal_type TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('blocker', 'high', 'medium', 'low')),
    blocks_release BOOLEAN NOT NULL DEFAULT FALSE,
    priority_score DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved', 'dismissed')),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    crop_refs_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    evidence_region_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    rubric_excerpt_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    proposed_half_marks INTEGER,
    max_half_marks INTEGER,
    first_reading_json JSONB,
    second_reading_json JSONB,
    reason TEXT NOT NULL,
    resolved_by TEXT,
    resolution_note TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, script_revision_id, question_id, criterion_id, signal_type)
);

CREATE INDEX IF NOT EXISTS idx_review_items_queue
    ON review_items (centre_id, batch_id, status, blocks_release DESC, priority_score DESC);

CREATE TABLE IF NOT EXISTS second_read_records (
    second_read_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    centre_id TEXT NOT NULL,
    script_revision_id TEXT NOT NULL REFERENCES script_revisions(script_revision_id) ON DELETE CASCADE,
    rubric_revision_id TEXT NOT NULL,
    question_id TEXT NOT NULL,
    criterion_id TEXT,
    evidence_region_ids_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    crop_refs_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    first_reading_json JSONB NOT NULL,
    second_reading_json JSONB,
    agreed BOOLEAN NOT NULL DEFAULT FALSE,
    resolved BOOLEAN NOT NULL DEFAULT FALSE,
    route_to_tutor BOOLEAN NOT NULL DEFAULT TRUE,
    disagreement_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS run_usage_telemetry (
    telemetry_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    centre_id TEXT NOT NULL,
    batch_id TEXT,
    stage TEXT NOT NULL,
    latency_ms INTEGER NOT NULL CHECK (latency_ms >= 0),
    input_tokens INTEGER NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
    output_tokens INTEGER NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
    image_count INTEGER NOT NULL DEFAULT 0 CHECK (image_count >= 0),
    provider_calls INTEGER NOT NULL DEFAULT 0 CHECK (provider_calls >= 0),
    cache_hits INTEGER NOT NULL DEFAULT 0 CHECK (cache_hits >= 0),
    retries INTEGER NOT NULL DEFAULT 0 CHECK (retries >= 0),
    budget_blocks INTEGER NOT NULL DEFAULT 0 CHECK (budget_blocks >= 0),
    reported_cost_micro_usd BIGINT NOT NULL DEFAULT 0 CHECK (reported_cost_micro_usd >= 0),
    human_checks INTEGER NOT NULL DEFAULT 0 CHECK (human_checks >= 0),
    release_blockers INTEGER NOT NULL DEFAULT 0 CHECK (release_blockers >= 0),
    metrics_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (run_id, stage)
);

INSERT INTO schema_migrations (version, description)
VALUES ('0010_verification_routing', 'Verification & routing: review_items, second_read_records, run_usage_telemetry')
ON CONFLICT (version) DO NOTHING;
