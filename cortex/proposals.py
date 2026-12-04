"""Proposals: Cortex may SUGGEST one narrow action, and a person decides. Phase 4 of Cortex.

Cortex never runs anything. A proposal is an ordinary request in the existing approval queue (core/approvals.py), so it has the same
guarantees as an agent's outside action: the exact input is stored and hashed, an approver must send the hash they saw, it can run
once, it expires unanswered, the queue per client is capped, and every step is audited. Only a signed-in admin or operator approving
it on the Approvals page makes it run. This module has no way to approve, and nothing in cortex/ may call the approval decision.

Off unless CORTEX_ENABLED=true AND CORTEX_PROPOSE=true. Switching CORTEX_PROPOSE off also stops anything already waiting from running.

The list of actions is closed and tiny, and each one is protective and reversible:
  pause_workflow   a workflow that failed repeatedly in 24 hours is switched off (enabled=0, unscheduled). Nothing is deleted or
                   changed: turn it back on with PATCH /api/v1/workflows/<name> {"enabled": true}.
Before anything runs, the request is checked again: the action is known, the input has exactly the expected fields, the workflow
still exists and belongs to the SAME client the proposal was made for.
"""
from __future__ import annotations

import logging
import os

from core import approvals
from core.auth import audit_log
from core.database import get_db

logger = logging.getLogger("claudeos.cortex")

SERVER = "@cortex"                     # marks an approval as Cortex's. An MCP server name cannot contain "@", so no connector can ever be mistaken for it
ACTIONS = ("pause_workflow",)
REASON = "Cortex saw this workflow fail repeatedly in the last 24 hours."
MAX_NAME = 200


def _flag(raw: str) -> bool:
    return raw.strip().lower() in ("1", "true", "yes", "on")


def enabled() -> bool:
    return _flag(os.environ.get("CORTEX_ENABLED", "false")) and _flag(os.environ.get("CORTEX_PROPOSE", "false"))


def max_per_cycle() -> int:
    try:
        return max(1, min(int(os.environ.get("CORTEX_MAX_PROPOSALS_PER_CYCLE", "3")), 20))
    except ValueError:
        return 3


def plan(signal: dict) -> dict | None:
    """What Cortex would propose for this signal, or None. Read-only."""
    if signal.get("kind") != "workflow_failing":
        return None
    with get_db() as conn:
        r = conn.execute("SELECT name, namespace, enabled FROM workflows WHERE name = ?", (signal["key"],)).fetchone()
    if not r or not r["enabled"] or (r["namespace"] or "global") != signal["namespace"]:
        return None
    return {"namespace": signal["namespace"], "tool": "pause_workflow", "tool_input": {"workflow": r["name"], "reason": REASON}}


def propose(signal: dict, insight_id: str) -> str | None:
    """Queue the proposal for a person. Returns the approval id, or None (nothing to propose, already waiting, or the queue is full)."""
    p = plan(signal)
    if not p:
        return None
    with get_db() as conn:
        waiting = conn.execute("SELECT id FROM action_approvals WHERE server = ? AND tool = ? AND namespace = ? AND input_hash = ? "
                               "AND status IN ('pending','executing')",
                               (SERVER, p["tool"], p["namespace"], approvals.input_hash(p["tool_input"]))).fetchone()
    if waiting:
        return None
    aid, _ = approvals.request(p["namespace"], "cortex", insight_id, f"cortex_{p['tool']}", SERVER, p["tool"], p["tool_input"])
    return aid


def run_action(tool: str, tool_input, namespace: str) -> tuple[bool, str]:
    """Called by the approval gate AFTER a person approved the exact stored input. Never raises; returns (ok, text for the approver)."""
    try:
        if not enabled():
            return False, "Cortex proposals are switched off (CORTEX_PROPOSE), so this was not run."
        if tool not in ACTIONS:
            return False, "Refused: Cortex has no such action."
        if not isinstance(tool_input, dict) or set(tool_input) != {"workflow", "reason"} or not isinstance(tool_input["workflow"], str) \
                or not tool_input["workflow"] or len(tool_input["workflow"]) > MAX_NAME:
            return False, "Refused: the stored input is not what this action expects."
        from workflows import registry
        from workflows.scheduler import unschedule_workflow
        wf = registry.get_by_name(tool_input["workflow"])
        if not wf:
            return False, "The workflow no longer exists; nothing was changed."
        if (wf.namespace or "global") != namespace:
            return False, "Refused: that workflow belongs to a different client."
        if not wf.enabled:
            return True, f"{wf.name} was already paused; nothing to do."
        wf.enabled = False
        registry.upsert(wf)
        if wf.trigger_type == "schedule":
            unschedule_workflow(wf.name)
        audit_log("cortex_workflow_paused", namespace=namespace, detail={"workflow": wf.name})
        return True, f"Paused {wf.name}. Turn it back on with PATCH /api/v1/workflows/{wf.name} and {{\"enabled\": true}}."
    except Exception as exc:
        logger.warning("Cortex action %s failed: %s", tool, exc)
        return False, "The action failed and nothing else was changed."
