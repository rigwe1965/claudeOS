-- Cortex (Phase 5): bounded autonomy. Two new tables, nothing existing is changed. Dropping them removes the feature.
-- A client must be opted in by an admin AND have earned it from recorded approvals (see cortex/autonomy.py) before Cortex may act alone.
CREATE TABLE IF NOT EXISTS cortex_autonomy_optin (
    namespace   TEXT NOT NULL,                      -- the client (namespaces.slug)
    action      TEXT NOT NULL,                      -- one of cortex.autonomy.ACTIONS
    enabled_by  TEXT NOT NULL DEFAULT '',
    enabled_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    PRIMARY KEY (namespace, action)
);

-- Everything Cortex did on its own, so a person can see it and undo it. A row with undone_at set also means "a person overruled Cortex
-- on this target": Cortex never acts on that target alone again.
CREATE TABLE IF NOT EXISTS cortex_autonomy_log (
    id          TEXT PRIMARY KEY,
    namespace   TEXT NOT NULL,
    action      TEXT NOT NULL,
    target      TEXT NOT NULL,                      -- e.g. the workflow name
    insight_id  TEXT NOT NULL DEFAULT '',
    acted_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    undone_at   TEXT NOT NULL DEFAULT '',
    undone_by   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_cortex_autonomy_log_ns ON cortex_autonomy_log(namespace, acted_at);
