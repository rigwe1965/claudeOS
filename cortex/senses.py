"""Senses: look at what already exists and report what needs attention. READ-ONLY: every statement here is a SELECT.

A signal is a plain dict: {namespace, kind, key, severity, title, detail}. `kind` + `key` become the fingerprint, so the same
problem is the same signal on every look (a ticket id, a workflow name, an agent name), never a number that changes.
Nothing here calls a model, sends anything or changes anything. Each sense is isolated: if one fails it is logged and skipped.
"""
from __future__ import annotations

import logging
import os

from core.database import get_db

logger = logging.getLogger("claudeos.cortex")

HARD_CAP = 500     # most signals one sense returns; a bigger backlog is itself the message and the rest would only be noise


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _int_env(raw: str, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(int(raw), high))
    except ValueError:
        return default


def stale_ticket_days() -> int:
    return _int_env(_env("CORTEX_STALE_TICKET_DAYS", "5"), 5, 1, 90)


def _sig(namespace, kind, key, severity, title, detail) -> dict:
    return {"namespace": namespace or "global", "kind": kind, "key": str(key), "severity": severity,
            "title": title[:200], "detail": detail[:600]}


def tickets_overdue(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT id, namespace, title, priority, assigned_to, sla_due_at FROM tickets "
        "WHERE status IN ('open','in_progress') AND sla_due_at IS NOT NULL AND datetime(sla_due_at) < datetime('now') "
        "ORDER BY priority, sla_due_at LIMIT ?", (HARD_CAP,)).fetchall()
    out = []
    for r in rows:
        who = r["assigned_to"] or "nobody"
        out.append(_sig(r["namespace"], "ticket_overdue", r["id"], "high" if (r["priority"] or 3) <= 2 else "medium",
                        f"Ticket past its deadline: {r['title']}",
                        f"Priority {r['priority']}, assigned to {who}, was due {r['sla_due_at']}."))
    return out


def tickets_stale(conn) -> list[dict]:
    days = stale_ticket_days()
    rows = conn.execute(
        "SELECT id, namespace, title, assigned_to, updated_at FROM tickets "
        "WHERE status IN ('open','in_progress') AND datetime(updated_at) < datetime('now', ?) "
        "AND NOT (sla_due_at IS NOT NULL AND datetime(sla_due_at) < datetime('now')) "      # already reported as overdue
        "ORDER BY updated_at LIMIT ?", (f"-{days} days", HARD_CAP)).fetchall()
    return [_sig(r["namespace"], "ticket_stale", r["id"], "low", f"Ticket untouched for {days}+ days: {r['title']}",
                 f"Assigned to {r['assigned_to'] or 'nobody'}, last change {r['updated_at']}.") for r in rows]


def workflows_failing(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT w.name, w.namespace, COUNT(*) AS n, MAX(r.started_at) AS last_at FROM workflow_runs r JOIN workflows w ON w.id = r.workflow_id "
        "WHERE r.status = 'failed' AND datetime(r.started_at) > datetime('now', '-24 hours') GROUP BY w.id HAVING n >= 2 LIMIT ?",
        (HARD_CAP,)).fetchall()
    return [_sig(r["namespace"], "workflow_failing", r["name"], "high" if r["n"] >= 5 else "medium",
                 f"Workflow keeps failing: {r['name']}", f"{r['n']} failed runs in the last 24 hours, the latest at {r['last_at']}.")
            for r in rows]


def agents_erroring(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT a.name AS agent, r.namespace, COUNT(*) AS total, SUM(r.status = 'failed') AS failed FROM agent_runs r "
        "JOIN agents a ON a.id = r.agent_id WHERE r.deleted_at IS NULL AND datetime(r.created_at) > datetime('now', '-24 hours') "
        "GROUP BY a.id, r.namespace HAVING failed >= 5 AND failed * 10 >= total * 3 LIMIT ?", (HARD_CAP,)).fetchall()
    return [_sig(r["namespace"], "agent_errors", r["agent"], "high", f"Agent failing often: {r['agent']}",
                 f"{r['failed']} of {r['total']} runs failed in the last 24 hours.") for r in rows]


def agents_declining(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT a.name AS agent, r.namespace, COUNT(*) AS n, AVG(r.eval_score) AS avg FROM agent_runs r JOIN agents a ON a.id = r.agent_id "
        "WHERE r.deleted_at IS NULL AND r.eval_score IS NOT NULL AND datetime(r.created_at) > datetime('now', '-7 days') "
        "GROUP BY a.id, r.namespace HAVING n >= 5 AND avg < 3.0 LIMIT ?", (HARD_CAP,)).fetchall()
    return [_sig(r["namespace"], "agent_quality", r["agent"], "medium", f"Answer quality is low: {r['agent']}",
                 f"Average judged score {r['avg']:.1f} of 5 over {r['n']} runs in the last 7 days.") for r in rows]


def approvals_expiring(conn) -> list[dict]:
    rows = conn.execute(
        "SELECT id, namespace, agent_name, tool_name, expires_at FROM action_approvals WHERE status = 'pending' "
        "AND datetime(expires_at) > datetime('now') AND datetime(expires_at) < datetime('now', '+4 hours') LIMIT ?", (HARD_CAP,)).fetchall()
    return [_sig(r["namespace"], "approval_expiring", r["id"], "medium", f"An agent action will expire unanswered: {r['tool_name']}",
                 f"Requested by {r['agent_name'] or 'an agent'}, expires {r['expires_at']}. Review it on the Approvals page.")
            for r in rows]


SENSES = (tickets_overdue, tickets_stale, workflows_failing, agents_erroring, agents_declining, approvals_expiring)


def observe() -> tuple[list[dict], bool]:
    """Everything that needs attention right now. Returns (signals, complete). `complete` is False if any sense failed, so the
    caller must not conclude that a problem has gone away just because its sense did not run."""
    signals, complete = [], True
    with get_db() as conn:
        for sense in SENSES:
            try:
                signals.extend(sense(conn))
            except Exception as exc:
                complete = False
                logger.warning("Cortex sense %s failed: %s", sense.__name__, exc)
    return signals, complete
