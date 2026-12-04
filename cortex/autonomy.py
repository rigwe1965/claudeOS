"""Bounded autonomy: Cortex may do ONE protective, reversible thing on its own, only where it has earned that. Phase 5 of Cortex.

Off unless CORTEX_ENABLED, CORTEX_PROPOSE and CORTEX_AUTONOMY are all true. Even then, Cortex acts alone for a client only when ALL of
these hold, and each is re-checked at the moment of acting:
  * an admin opted that client in for that action (cortex_autonomy_optin), and could only do so once the evidence below was met;
  * evidence: in the last 90 days people approved at least 5 of Cortex's proposals of that action for that client, at least 90% of the
    decisions were approvals, and nobody denied one in the last 30 days (counted from the approval queue, which Cortex cannot write to);
  * budget: at most CORTEX_MAX_AUTO_PER_DAY actions per client in 24 hours (default 1);
  * no human override: if a person ever undid Cortex on that target, Cortex never acts on it alone again.
The only action is pausing a workflow that failed repeatedly (same checks as proposals.run_action: same client, known input). Every action
is written to cortex_autonomy_log and the audit log, shown on the Insights page, and undone with one click (undo re-enables the workflow
and its schedule). Anything that does not qualify is still PROPOSED for a person, exactly as in phase 4.
This module never touches the approval queue except to read it, and nothing here can approve anything.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

from core.auth import audit_log
from core.database import get_db
from core.utils import new_id
from cortex import proposals

logger = logging.getLogger("claudeos.cortex")

ACTIONS = ("pause_workflow",)
WINDOW_DAYS = 90
MIN_APPROVED = 5
MIN_SHARE = 0.9
QUIET_DENY_DAYS = 30


def _stamp(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def enabled() -> bool:
    return proposals.enabled() and proposals._flag(os.environ.get("CORTEX_AUTONOMY", "false"))


def max_per_day() -> int:
    try:
        return max(1, min(int(os.environ.get("CORTEX_MAX_AUTO_PER_DAY", "1")), 10))
    except ValueError:
        return 1


def evidence(namespace: str, action: str = "pause_workflow") -> dict:
    """What people decided on Cortex's proposals of this action for this client. Read-only."""
    since = _stamp(_now() - timedelta(days=WINDOW_DAYS))
    recent = _stamp(_now() - timedelta(days=QUIET_DENY_DAYS))
    with get_db() as conn:
        rows = conn.execute("SELECT status, decided_by, decided_at FROM action_approvals WHERE server = ? AND tool = ? AND namespace = ? "
                            "AND status IN ('executed','denied') AND decided_at >= ?", (proposals.SERVER, action, namespace, since)).fetchall()
    approved = sum(1 for r in rows if r["status"] == "executed" and r["decided_by"])
    denied = sum(1 for r in rows if r["status"] == "denied")
    recent_denied = sum(1 for r in rows if r["status"] == "denied" and r["decided_at"] >= recent)
    share = approved / (approved + denied) if approved + denied else 0.0
    earned = approved >= MIN_APPROVED and share >= MIN_SHARE and recent_denied == 0
    return {"namespace": namespace, "action": action, "approved": approved, "denied": denied, "share": round(share, 2), "needed": MIN_APPROVED,
            "recent_denied": recent_denied, "earned": earned}


def opted_in(namespace: str, action: str) -> bool:
    with get_db() as conn:
        return conn.execute("SELECT 1 FROM cortex_autonomy_optin WHERE namespace = ? AND action = ?", (namespace, action)).fetchone() is not None


def set_optin(namespace: str, action: str, on: bool, username: str) -> dict:
    """An admin opts a client in or out. Opting in is refused until the evidence is met. Raises ValueError with a plain reason."""
    if action not in ACTIONS:
        raise ValueError("Unknown action.")
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM namespaces WHERE slug = ?", (namespace,)).fetchone():
            raise ValueError("Unknown client.")
    ev = evidence(namespace, action)
    if on and not ev["earned"]:
        raise ValueError(f"Not earned yet: {ev['approved']} of {MIN_APPROVED} approvals needed, {round(ev['share'] * 100)}% approved, "
                         f"{ev['recent_denied']} denied in the last {QUIET_DENY_DAYS} days.")
    with get_db() as conn:
        if on:
            conn.execute("INSERT OR REPLACE INTO cortex_autonomy_optin(namespace, action, enabled_by) VALUES (?,?,?)", (namespace, action, username))
        else:
            conn.execute("DELETE FROM cortex_autonomy_optin WHERE namespace = ? AND action = ?", (namespace, action))
    audit_log("cortex_autonomy_set", username=username, namespace=namespace, detail={"action": action, "on": bool(on)})
    return {"namespace": namespace, "action": action, "on": bool(on), "evidence": ev}


def check(namespace: str, action: str, target: str) -> tuple[bool, str]:
    """May Cortex do this alone, right now? Returns (allowed, plain reason). Read-only."""
    if not enabled():
        return False, "autonomy is off"
    if action not in ACTIONS:
        return False, "no such action"
    if not opted_in(namespace, action):
        return False, "this client is not opted in"
    ev = evidence(namespace, action)
    if not ev["earned"]:
        return False, "the approval record does not support it yet"
    since = _stamp(_now() - timedelta(hours=24))
    with get_db() as conn:
        today = conn.execute("SELECT COUNT(*) AS n FROM cortex_autonomy_log WHERE namespace = ? AND acted_at >= ?", (namespace, since)).fetchone()["n"]
        overruled = conn.execute("SELECT 1 FROM cortex_autonomy_log WHERE namespace = ? AND action = ? AND target = ? AND undone_at != ''",
                                 (namespace, action, target)).fetchone()
    if today >= max_per_day():
        return False, "the daily limit for this client is used"
    if overruled:
        return False, "a person undid Cortex on this before"
    return True, ""


def act(signal: dict, insight_id: str) -> str | None:
    """Do the action alone if (and only if) everything allows it. Returns the log id, or None (then the caller proposes it instead)."""
    try:
        p = proposals.plan(signal)
        if not p:
            return None
        ok, _why = check(p["namespace"], p["tool"], p["tool_input"]["workflow"])
        if not ok:
            return None
        done, text = proposals.run_action(p["tool"], p["tool_input"], p["namespace"])
        if not done:
            logger.warning("Cortex autonomous action refused or failed: %s", text)
            return None
        aid = new_id()
        with get_db() as conn:
            conn.execute("INSERT INTO cortex_autonomy_log(id, namespace, action, target, insight_id) VALUES (?,?,?,?,?)",
                         (aid, p["namespace"], p["tool"], p["tool_input"]["workflow"], insight_id))
        audit_log("cortex_auto_action", namespace=p["namespace"], detail={"action": p["tool"], "target": p["tool_input"]["workflow"], "id": aid})
        return aid
    except Exception as exc:
        logger.warning("Cortex autonomous action failed (nothing else was changed): %s", exc)
        return None


def would_act(signal: dict) -> bool:
    """Read-only, for a dry run."""
    p = proposals.plan(signal)
    return bool(p and check(p["namespace"], p["tool"], p["tool_input"]["workflow"])[0])


def undo(action_id: str, username: str) -> dict | None:
    """A person undoes what Cortex did alone: the workflow is switched back on and rescheduled. Also marks the target as overruled."""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM cortex_autonomy_log WHERE id = ? AND undone_at = ''", (action_id,)).fetchone()
    if not row:
        return None
    from workflows import registry
    from workflows.scheduler import schedule_workflow
    wf = registry.get_by_name(row["target"])
    if wf and (wf.namespace or "global") == row["namespace"] and not wf.enabled:
        wf.enabled = True
        registry.upsert(wf)
        if wf.trigger_type == "schedule":
            schedule_workflow(wf.name, wf.trigger_spec)
    with get_db() as conn:
        cur = conn.execute("UPDATE cortex_autonomy_log SET undone_at = ?, undone_by = ? WHERE id = ? AND undone_at = ''", (_stamp(_now()), username, action_id))
        if cur.rowcount != 1:
            return None
    audit_log("cortex_auto_undone", username=username, namespace=row["namespace"], detail={"target": row["target"], "id": action_id})
    return {"id": action_id, "namespace": row["namespace"], "target": row["target"], "undone_by": username}


def actions(limit: int = 50) -> list[dict]:
    with get_db() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM cortex_autonomy_log ORDER BY acted_at DESC LIMIT ?", (max(1, min(int(limit), 200)),)).fetchall()]


def overview() -> dict:
    with get_db() as conn:
        clients = [r["slug"] for r in conn.execute("SELECT slug FROM namespaces ORDER BY slug").fetchall()]
    rows = []
    for ns in clients:
        ev = evidence(ns)
        if ev["approved"] or ev["denied"] or opted_in(ns, "pause_workflow"):
            rows.append({**ev, "opted_in": opted_in(ns, "pause_workflow")})
    return {"enabled": enabled(), "max_per_day": max_per_day(), "needed": MIN_APPROVED, "min_share": MIN_SHARE, "clients": rows, "actions": actions()}
