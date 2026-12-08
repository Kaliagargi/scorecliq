-- Stage 01A · Paid provider gateway schema
-- Transactionally enforced run/window budgets, atomic attempt claims/reservations, and usage ledger.

CREATE TABLE IF NOT EXISTS budget_windows (
    window_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    scope_type TEXT NOT NULL CHECK (scope_type IN ('run', 'window')),
    max_paid_calls INTEGER NOT NULL CHECK (max_paid_calls >= 0),
    max_cost_micro_usd BIGINT NOT NULL CHECK (max_cost_micro_usd >= 0),
    used_paid_calls INTEGER NOT NULL DEFAULT 0 CHECK (used_paid_calls >= 0),
    reserved_cost_micro_usd BIGINT NOT NULL DEFAULT 0 CHECK (reserved_cost_micro_usd >= 0),
    settled_cost_micro_usd BIGINT NOT NULL DEFAULT 0 CHECK (settled_cost_micro_usd >= 0),
    uncertain_cost_micro_usd BIGINT NOT NULL DEFAULT 0 CHECK (uncertain_cost_micro_usd >= 0),
    blocked_calls INTEGER NOT NULL DEFAULT 0 CHECK (blocked_calls >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS provider_attempts (
    attempt_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    centre_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    request_claim TEXT NOT NULL,
    cache_key TEXT NOT NULL,
    provider_alias TEXT NOT NULL,
    model_name TEXT NOT NULL,
    rate_card_revision TEXT NOT NULL,
    attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
    is_retry BOOLEAN NOT NULL DEFAULT FALSE,
    reserved_cost_micro_usd BIGINT NOT NULL CHECK (reserved_cost_micro_usd >= 0),
    actual_cost_micro_usd BIGINT,
    input_tokens_bound INTEGER NOT NULL CHECK (input_tokens_bound >= 0),
    output_tokens_bound INTEGER NOT NULL CHECK (output_tokens_bound >= 0),
    image_count_bound INTEGER NOT NULL CHECK (image_count_bound >= 0),
    observed_input_tokens INTEGER,
    observed_output_tokens INTEGER,
    status TEXT NOT NULL CHECK (status IN ('reserved', 'dispatching', 'succeeded', 'failed', 'uncertain', 'blocked')),
    run_window_id TEXT NOT NULL REFERENCES budget_windows(window_id),
    broad_window_id TEXT REFERENCES budget_windows(window_id),
    dispatched_at TIMESTAMPTZ,
    settled_at TIMESTAMPTZ,
    error_code TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, run_id, request_claim, attempt_number)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_provider_attempts_active_claim
    ON provider_attempts (centre_id, request_claim)
    WHERE status IN ('reserved', 'dispatching', 'succeeded', 'uncertain');

CREATE TABLE IF NOT EXISTS provider_usage_ledger (
    ledger_id TEXT PRIMARY KEY,
    attempt_id TEXT REFERENCES provider_attempts(attempt_id) ON DELETE CASCADE,
    run_id TEXT NOT NULL,
    centre_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('cache_hit', 'settled', 'uncertain', 'failed', 'blocked')),
    reserved_cost_micro_usd BIGINT NOT NULL DEFAULT 0,
    reported_cost_micro_usd BIGINT NOT NULL DEFAULT 0,
    uncertain_cost_micro_usd BIGINT NOT NULL DEFAULT 0,
    is_retry BOOLEAN NOT NULL DEFAULT FALSE,
    provider_alias TEXT NOT NULL,
    model_name TEXT NOT NULL,
    outcome_detail TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_provider_usage_ledger_run_id
    ON provider_usage_ledger (run_id, stage);

INSERT INTO schema_migrations (version, description)
VALUES ('0002_provider_gateway', 'Paid provider gateway: budget_windows, provider_attempts, provider_usage_ledger')
ON CONFLICT (version) DO NOTHING;
