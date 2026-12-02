-- Approval gates: an agent asked to do something outside ClaudeOS (a write through an MCP connector). The action is NOT run;
-- it waits here until an admin or operator approves or denies it. On approval the exact stored input runs once.
CREATE TABLE IF NOT EXISTS action_approvals (
    id            TEXT PRIMARY KEY,
    namespace     TEXT NOT NULL,                 -- the client the agent was working for
    agent_name    TEXT NOT NULL DEFAULT '',
    run_id        TEXT NOT NULL DEFAULT '',
    tool_name     TEXT NOT NULL,                 -- as the agent saw it: mcp_<server>_<tool>
    server        TEXT NOT NULL,
    tool          TEXT NOT NULL,
    tool_input    TEXT NOT NULL,                 -- JSON, exactly what will run
    input_hash    TEXT NOT NULL,                 -- sha256 of the canonical JSON; checked again before running
    status        TEXT NOT NULL DEFAULT 'pending',  -- pending | executing | executed | failed | denied | expired
    requested_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    expires_at    TEXT NOT NULL,
    decided_by    TEXT NOT NULL DEFAULT '',
    decided_at    TEXT NOT NULL DEFAULT '',
    decision_note TEXT NOT NULL DEFAULT '',
    result_text   TEXT NOT NULL DEFAULT ''       -- what the connector answered (capped), or the error
);
CREATE INDEX IF NOT EXISTS idx_action_approvals_status ON action_approvals(status, namespace, requested_at);
