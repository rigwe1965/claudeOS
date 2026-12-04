-- Cortex (Phase 1): a proactive layer that WATCHES, THINKS and RECOMMENDS. It never acts. Off unless CORTEX_ENABLED=true.
-- Only new tables: nothing existing is altered. Dropping both tables removes the feature without touching anything else.
CREATE TABLE IF NOT EXISTS cortex_insights (
    id           TEXT PRIMARY KEY,
    namespace    TEXT NOT NULL,                   -- the client this is about; an insight never mixes clients
    kind         TEXT NOT NULL,                   -- ticket_overdue | ticket_stale | workflow_failing | agent_errors | agent_quality | approval_expiring
    fingerprint  TEXT NOT NULL,                   -- kind + the thing it is about; the same problem is never recorded twice while it is open
    severity     TEXT NOT NULL DEFAULT 'medium',  -- low | medium | high
    title        TEXT NOT NULL,
    detail       TEXT NOT NULL DEFAULT '',        -- plain facts from the database
    why          TEXT NOT NULL DEFAULT '',        -- optional: the model's reading of why it matters (plain text, capped)
    next_step    TEXT NOT NULL DEFAULT '',        -- a suggestion for a person; nothing runs from it
    source       TEXT NOT NULL DEFAULT 'rules',   -- rules | llm
    status       TEXT NOT NULL DEFAULT 'new',     -- new | acknowledged | dismissed | resolved (the cause went away by itself)
    created_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    decided_by   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_cortex_insights_status ON cortex_insights(status, namespace, created_at);
CREATE INDEX IF NOT EXISTS idx_cortex_insights_fp ON cortex_insights(namespace, fingerprint, created_at);

-- One row per thinking cycle: what it saw, what it produced and what the model cost. This is the audit trail and the daily budget counter.
CREATE TABLE IF NOT EXISTS cortex_cycles (
    id           TEXT PRIMARY KEY,
    started_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    signals      INTEGER NOT NULL DEFAULT 0,
    created      INTEGER NOT NULL DEFAULT 0,
    resolved     INTEGER NOT NULL DEFAULT 0,
    llm_calls    INTEGER NOT NULL DEFAULT 0,
    tokens_in    INTEGER NOT NULL DEFAULT 0,
    tokens_out   INTEGER NOT NULL DEFAULT 0,
    note         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_cortex_cycles_started ON cortex_cycles(started_at);
