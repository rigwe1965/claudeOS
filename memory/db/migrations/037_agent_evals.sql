-- Agent evals: saved test questions per agent, run on demand, scored by plain checks. Two new tables, nothing existing is changed.
-- Dropping them removes the feature. An eval run never writes to agent_runs, memory or any client workspace.
CREATE TABLE IF NOT EXISTS eval_runs (
    id           TEXT PRIMARY KEY,
    agent        TEXT NOT NULL,
    agent_hash   TEXT NOT NULL DEFAULT '',          -- fingerprint of the agent's prompt, model and settings when the run started
    model        TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'running',   -- running | done | stopped (a spending limit was reached) | failed
    total        INTEGER NOT NULL DEFAULT 0,
    passed       INTEGER NOT NULL DEFAULT 0,
    failed       INTEGER NOT NULL DEFAULT 0,
    errors       INTEGER NOT NULL DEFAULT 0,        -- the model call itself failed: neither a pass nor a fail
    skipped      INTEGER NOT NULL DEFAULT 0,
    cost_usd     REAL NOT NULL DEFAULT 0,           -- an estimate from list prices
    started_by   TEXT NOT NULL DEFAULT '',
    started_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    finished_at  TEXT,
    note         TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_eval_runs_agent ON eval_runs (agent, started_at);

CREATE TABLE IF NOT EXISTS eval_results (
    id          TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL,
    case_id     TEXT NOT NULL,
    status      TEXT NOT NULL,                      -- pass | fail | error | skipped
    failures    TEXT NOT NULL DEFAULT '[]',         -- JSON list of the checks that did not hold
    output      TEXT NOT NULL DEFAULT '',           -- the agent's answer, cut at 6000 characters
    tokens_in   INTEGER NOT NULL DEFAULT 0,
    tokens_out  INTEGER NOT NULL DEFAULT 0,
    cost_usd    REAL NOT NULL DEFAULT 0,
    latency_ms  INTEGER NOT NULL DEFAULT 0,
    error       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);
CREATE INDEX IF NOT EXISTS idx_eval_results_run ON eval_results (run_id);
CREATE INDEX IF NOT EXISTS idx_eval_results_created ON eval_results (created_at);
