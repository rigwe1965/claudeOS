-- Scheduled client reports: a plain summary of the work done for a client, queued for a person to approve before anything is emailed.
-- Two new tables, nothing existing is changed. Dropping them removes the feature.
CREATE TABLE IF NOT EXISTS client_report_settings (
    namespace   TEXT PRIMARY KEY,
    enabled     INTEGER NOT NULL DEFAULT 0,        -- 0 until an admin turns it on for this client
    frequency   TEXT NOT NULL DEFAULT 'weekly',    -- weekly | monthly
    send_day    INTEGER NOT NULL DEFAULT 0,        -- weekly: 0 = Monday .. 6 = Sunday; monthly: day of the month, 1 to 28
    hour        INTEGER NOT NULL DEFAULT 8,        -- local hour (the computer's time zone, see core/tz.py) from which the report may be drafted
    recipient   TEXT NOT NULL DEFAULT '',          -- where an approved report is emailed
    updated_by  TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS client_reports (
    id            TEXT PRIMARY KEY,
    namespace     TEXT NOT NULL,
    period_start  TEXT NOT NULL,                   -- UTC, inclusive
    period_end    TEXT NOT NULL,                   -- UTC, exclusive
    status        TEXT NOT NULL DEFAULT 'queued',  -- queued (waiting for approval) | sent | failed | denied | expired | skipped (nothing to report, or the queue was full)
    approval_id   TEXT NOT NULL DEFAULT '',
    recipient     TEXT NOT NULL DEFAULT '',
    subject       TEXT NOT NULL DEFAULT '',
    body          TEXT NOT NULL DEFAULT '',        -- the exact text a person approves and the client receives
    note          TEXT NOT NULL DEFAULT '',
    created_by    TEXT NOT NULL DEFAULT '',        -- a username, or 'schedule'
    created_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    finished_at   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_client_reports_ns ON client_reports (namespace, period_start);
