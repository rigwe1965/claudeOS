-- Cortex (Phase 3): what each client cares about, and what people did with past insights. Additive only.
-- One new table, one new column. Nothing existing is changed or rewritten. Dropping the table and the column removes the feature.
CREATE TABLE IF NOT EXISTS cortex_client_profile (
    namespace     TEXT PRIMARY KEY,                -- the client (namespaces.slug)
    goals         TEXT NOT NULL DEFAULT '',        -- plain text written by a person: what this client needs most (capped)
    muted_kinds   TEXT NOT NULL DEFAULT '[]',      -- JSON list of insight kinds a person asked Cortex not to raise for this client
    min_severity  TEXT NOT NULL DEFAULT 'low',     -- low | medium | high: raise this level and above
    updated_at    TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_by    TEXT NOT NULL DEFAULT ''
);

-- What a PERSON chose (acknowledged | dismissed). `status` can later become `resolved` and `decided_by` is then 'cortex', so the
-- person's choice would be lost; this column keeps it, and is what Cortex learns from.
ALTER TABLE cortex_insights ADD COLUMN decision TEXT NOT NULL DEFAULT '';
UPDATE cortex_insights SET decision = status WHERE status IN ('acknowledged', 'dismissed');
