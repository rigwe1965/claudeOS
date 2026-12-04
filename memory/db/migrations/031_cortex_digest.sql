-- Cortex (Phase 2): remember which insights were already mentioned in a digest email, so none is mentioned twice.
-- One additive column on a Cortex table (030). Nothing else is altered. Empty string = not yet in a digest.
ALTER TABLE cortex_insights ADD COLUMN digested_at TEXT NOT NULL DEFAULT '';
