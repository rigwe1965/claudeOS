-- Cortex (Phase 4): an insight can point at the proposed fix that is waiting for a person on the Approvals page. Additive only.
-- The proposal itself is an ordinary row in action_approvals (migration 029), so it gets the same hash, expiry, once-only and audit rules.
ALTER TABLE cortex_insights ADD COLUMN proposal_id TEXT NOT NULL DEFAULT '';
