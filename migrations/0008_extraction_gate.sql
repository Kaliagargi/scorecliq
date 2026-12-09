-- Stage 06A · Extraction acceptance test schema
-- Persists development/holdout extraction benchmark runs and gate decisions.

CREATE TABLE IF NOT EXISTS extraction_evaluations (
    eval_run_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    exam_id TEXT,
    split_name TEXT NOT NULL CHECK (split_name IN ('development', 'holdout')),
    mode TEXT NOT NULL CHECK (mode IN ('dry_run', 'replay', 'live')),
    gate_passed BOOLEAN NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pass', 'blocked', 'planned')),
    report_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO schema_migrations (version, description)
VALUES ('0008_extraction_gate', 'Extraction acceptance test: extraction_evaluations')
ON CONFLICT (version) DO NOTHING;
