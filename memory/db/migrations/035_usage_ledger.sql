-- Usage ledger and spend limits. Three new tables, nothing existing is changed. Dropping them removes the feature.
-- One row per model call (agent run, stream, tool step, eval, consolidation, Cortex), so cost is exact per model and nothing is missed.
CREATE TABLE IF NOT EXISTS llm_usage (
    id          TEXT PRIMARY KEY,
    ts          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    namespace   TEXT NOT NULL DEFAULT '',          -- the client the call was for ('' = not tied to a client)
    source      TEXT NOT NULL DEFAULT '',          -- agent | stream | tool | eval | consolidation | cortex
    agent       TEXT NOT NULL DEFAULT '',
    run_id      TEXT NOT NULL DEFAULT '',
    model       TEXT NOT NULL DEFAULT '',
    tokens_in   INTEGER NOT NULL DEFAULT 0,
    tokens_out  INTEGER NOT NULL DEFAULT 0,
    cache_read  INTEGER NOT NULL DEFAULT 0,
    cache_write INTEGER NOT NULL DEFAULT 0,
    cost_usd    REAL NOT NULL DEFAULT 0              -- an estimate from core/models.py list prices
);
CREATE INDEX IF NOT EXISTS idx_llm_usage_ns_ts ON llm_usage (namespace, ts);
CREATE INDEX IF NOT EXISTS idx_llm_usage_ts ON llm_usage (ts);

-- A monthly limit in USD per client. The namespace '*' is the limit for the whole system.
CREATE TABLE IF NOT EXISTS usage_budgets (
    namespace   TEXT PRIMARY KEY,
    monthly_usd REAL NOT NULL,
    updated_by  TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

-- Which alert mails were already sent, so each one goes out once per month (or per day for a spike).
CREATE TABLE IF NOT EXISTS usage_alerts (
    namespace   TEXT NOT NULL,
    period      TEXT NOT NULL,                      -- 2026-12 for a monthly alert, 2026-12-04 for a spike
    kind        TEXT NOT NULL,                      -- warn | limit | spike
    sent_at     TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (namespace, period, kind)
);
