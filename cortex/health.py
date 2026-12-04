"""Cortex health: one read-only picture of whether Cortex is working and how close each client is to earning autonomy.

Reads Cortex's own tables and the approval rows that carry Cortex's marker. It changes nothing, calls no model, sends nothing, and
returns only counts, times and client names (no ticket or workflow text). Shown on the Insights page and at GET /api/v1/cortex/health.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.database import get_db
from cortex import autonomy, brain, digest, proposals

WINDOW_DAYS = 30


def _age_minutes(stamp: str | None) -> int | None:
    if not stamp:
        return None
    try:
        return max(0, int((brain._now() - datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)).total_seconds() // 60))
    except Exception:
        return None


def snapshot() -> dict:
    since = brain._stamp(brain._now() - timedelta(days=WINDOW_DAYS))
    with get_db() as conn:
        last = conn.execute("SELECT started_at, signals, created, resolved, note FROM cortex_cycles ORDER BY started_at DESC LIMIT 1").fetchone()
        cycles = conn.execute("SELECT COUNT(*) AS n FROM cortex_cycles WHERE started_at >= ?", (since,)).fetchone()["n"]
        insights = {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, COUNT(*) AS n FROM cortex_insights WHERE created_at >= ? GROUP BY status", (since,)).fetchall()}
        props = {r["status"]: r["n"] for r in conn.execute(
            "SELECT status, COUNT(*) AS n FROM action_approvals WHERE server = ? AND requested_at >= ? GROUP BY status",
            (proposals.SERVER, since)).fetchall()}
        acted = conn.execute("SELECT COUNT(*) AS n, SUM(CASE WHEN COALESCE(undone_at, '') != '' THEN 1 ELSE 0 END) AS undone "
                             "FROM cortex_autonomy_log WHERE acted_at >= ?", (since,)).fetchone()
    on = brain.enabled()
    age = _age_minutes(last["started_at"]) if last else None
    interval = brain.interval_minutes()
    # a cycle should happen every `interval` minutes; allow three missed ones before calling it stalled
    stalled = on and (age is None or age > interval * 3 + 5)
    if not on:
        state, message = "off", "Cortex is switched off."
    elif last is None:
        state, message = "waiting", "Cortex is on but has not completed a look yet."
    elif stalled:
        state, message = "stalled", "Cortex has not looked for a while. Check that the API server is running and its scheduler started."
    elif last["note"]:
        state, message = "degraded", "The last look was partial: one source failed or hit its cap. Nothing was auto-resolved."
    else:
        state, message = "ok", "Cortex is looking on schedule."
    decided = props.get("executed", 0) + props.get("denied", 0)
    return {
        "state": state, "message": message, "window_days": WINDOW_DAYS,
        "switches": {"enabled": on, "propose": proposals.enabled(), "autonomy": autonomy.enabled(), "llm": brain.llm_enabled(),
                     "digest": digest.enabled(), "notify": digest.notice_enabled()},
        "last_cycle": {"minutes_ago": age, "interval_min": interval, "signals": last["signals"] if last else None,
                       "created": last["created"] if last else None} if last else None,
        "cycles": cycles, "insights": insights,
        "proposals": {"by_status": props, "waiting": props.get("pending", 0) + props.get("executing", 0), "decided": decided,
                      "approved": props.get("executed", 0), "denied": props.get("denied", 0), "expired": props.get("expired", 0)},
        "autonomous": {"acted": acted["n"] or 0, "undone": acted["undone"] or 0},
        "clients": autonomy.overview()["clients"],
        "needed": autonomy.MIN_APPROVED,
    }
