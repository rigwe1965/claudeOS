"""Usage ledger and spend limits: what every model call cost, per client, per model, per day, and a monthly ceiling.

Three parts, each safe on its own:

  * LEDGER (USAGE_LEDGER, default on). Every model call writes one row to `llm_usage` with the real model and token counts, so cost is
    exact per model and nothing is missed (the old view priced every token at the default model's rate and never saw eval,
    consolidation or Cortex calls). Passive: `record()` never raises and never delays or fails a run.
  * LIMITS (USAGE_BUDGET_ENFORCE, default off). A monthly USD limit per client, and one for the whole system (namespace '*').
    When enforcing, a client at its limit gets no new model calls until an admin raises the limit; the run fails with a plain message.
    If the meter itself breaks, calls are allowed (a broken meter must never stop the business).
  * ALERTS (USAGE_ALERTS, default off). One mail when a limit is nearly used (USAGE_WARN_PCT, default 80) and one when it is reached,
    each once per month, plus one mail when a day's spend is far above the recent norm. Counts only, no client text.

Costs are estimates from the list prices in core/models.py. Cached input tokens are priced at Anthropic's published multipliers.
"""
from __future__ import annotations

import html
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone

from core.database import get_db
from core.utils import new_id

logger = logging.getLogger("claudeos.usage")

GLOBAL = "*"                      # the budget row for the whole system
CACHE_READ_FACTOR = 0.10          # cached input is billed at 10% of the input price
CACHE_WRITE_FACTOR = 1.25         # writing a 5-minute cache entry is billed at 125%
SPIKE_FACTOR = 3.0                # a day this many times the recent daily average is a spike
SPIKE_MIN_USD = 1.0               # ...and it must also be at least this much, so small numbers never alarm
SPIKE_HISTORY_DAYS = 7
SPIKE_MIN_DAYS_OF_HISTORY = 3     # a brand-new client has no "normal" yet, so it cannot spike
MAX_BUDGET_USD = 1_000_000
_THROTTLE_S = 30                  # look at alert conditions at most this often per client

_lock = threading.Lock()
_last_alert_check: dict[str, float] = {}


class BudgetExceeded(Exception):
    """Raised before a model call when enforcement is on and a limit is reached. The message is safe to show a client (no amounts)."""


# ---- switches --------------------------------------------------------------------------------------------------------

def _flag(raw: str) -> bool:
    return raw.strip().lower() in ("1", "true", "yes", "on")


def ledger_on() -> bool:
    return _flag(os.environ.get("USAGE_LEDGER", "true"))


def enforcing() -> bool:
    return _flag(os.environ.get("USAGE_BUDGET_ENFORCE", "false"))


def alerts_on() -> bool:
    return _flag(os.environ.get("USAGE_ALERTS", "false"))


def warn_pct() -> int:
    try:
        return max(1, min(int(os.environ.get("USAGE_WARN_PCT", "80")), 99))
    except ValueError:
        return 80


def settings() -> dict:
    return {"ledger": ledger_on(), "enforce": enforcing(), "alerts": alerts_on(), "warn_pct": warn_pct()}


# ---- cost and recording ----------------------------------------------------------------------------------------------

def cost_of(model: str, tokens_in: int, tokens_out: int, cache_read: int = 0, cache_write: int = 0) -> float:
    from core.models import estimate_cost, price_per_mtok
    price_in = price_per_mtok(model or None)[0]
    cached = (cache_read * CACHE_READ_FACTOR + cache_write * CACHE_WRITE_FACTOR) / 1_000_000 * price_in
    return estimate_cost(tokens_in, tokens_out, model or None) + cached


def _n(value) -> int:
    """A token count from an SDK usage object. Anything that is not a plain number counts as 0."""
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def record(*, namespace: str, source: str, model: str, tokens_in: int = 0, tokens_out: int = 0,
           cache_read: int = 0, cache_write: int = 0, agent: str = "", run_id: str = "") -> None:
    """Write one ledger row. Never raises: a failure here is logged and the model call it describes is unaffected."""
    if not ledger_on():
        return
    try:
        cost = cost_of(model, tokens_in, tokens_out, cache_read, cache_write)
        with get_db() as conn:
            conn.execute(
                "INSERT INTO llm_usage (id, namespace, source, agent, run_id, model, tokens_in, tokens_out, cache_read, cache_write, cost_usd) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (new_id(), namespace or "", source, agent or "", run_id or "", model or "", tokens_in, tokens_out, cache_read, cache_write, cost))
    except Exception as exc:
        logger.warning("Usage ledger write failed (the model call is unaffected): %s", exc)
        return
    try:
        _after_record(namespace or "")
    except Exception as exc:
        logger.warning("Usage alert check failed (nothing else is affected): %s", exc)


def record_response(response, *, namespace: str, source: str, model: str = "", agent: str = "", run_id: str = "") -> None:
    """Record the usage carried by an SDK response. Never raises."""
    try:
        usage = getattr(response, "usage", None)
        answered = getattr(response, "model", None)
        record(namespace=namespace, source=source, model=answered if isinstance(answered, str) and answered else model,
               tokens_in=_n(getattr(usage, "input_tokens", 0)), tokens_out=_n(getattr(usage, "output_tokens", 0)),
               cache_read=_n(getattr(usage, "cache_read_input_tokens", 0)), cache_write=_n(getattr(usage, "cache_creation_input_tokens", 0)),
               agent=agent, run_id=run_id)
    except Exception as exc:
        logger.warning("Usage ledger could not read a response (the model call is unaffected): %s", exc)


# ---- spend and limits ------------------------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def month_start(now: datetime | None = None) -> str:
    return (now or _now()).strftime("%Y-%m-01T00:00:00Z")


def _spent(since: str, until: str | None = None, namespace: str | None = None) -> float:
    sql, args = "SELECT COALESCE(SUM(cost_usd), 0) AS s FROM llm_usage WHERE ts >= ?", [since]
    if until:
        sql, args = sql + " AND ts < ?", args + [until]
    if namespace is not None:
        sql, args = sql + " AND namespace = ?", args + [namespace]
    with get_db() as conn:
        return float(conn.execute(sql, args).fetchone()["s"])


def spent_this_month(namespace: str | None = None) -> float:
    """Spend so far this UTC month for one client, or for everything when namespace is None or '*'."""
    return _spent(month_start(), namespace=None if namespace in (None, GLOBAL) else namespace)


def limits() -> dict[str, float]:
    with get_db() as conn:
        return {r["namespace"]: float(r["monthly_usd"]) for r in conn.execute("SELECT namespace, monthly_usd FROM usage_budgets")}


def status(namespace: str, all_limits: dict | None = None) -> dict:
    """Where one client (or '*', the whole system) stands against its monthly limit. state: none | ok | warn | limit."""
    limit = (all_limits if all_limits is not None else limits()).get(namespace)
    spent = spent_this_month(namespace)
    if not limit:
        return {"namespace": namespace, "limit_usd": None, "spent_usd": round(spent, 4), "pct": None, "state": "none"}
    pct = spent / limit * 100
    state = "limit" if pct >= 100 else "warn" if pct >= warn_pct() else "ok"
    return {"namespace": namespace, "limit_usd": limit, "spent_usd": round(spent, 4), "pct": round(pct, 1), "state": state}


def blocked(namespace: str) -> str:
    """The plain reason a model call for this client must not happen right now, or '' when it may. Fails open."""
    if not enforcing():
        return ""
    try:
        have = limits()
        if not have:
            return ""
        if namespace and status(namespace, have)["state"] == "limit":
            return "The monthly spending limit for this workspace has been reached. An admin can raise it on the Observability page."
        if status(GLOBAL, have)["state"] == "limit":
            return "The system-wide monthly spending limit has been reached. An admin can raise it on the Observability page."
    except Exception as exc:
        logger.warning("Usage limit check failed, allowing the call: %s", exc)
    return ""


def check(namespace: str) -> None:
    """Raise BudgetExceeded when a model call for this client must not happen. Does nothing unless USAGE_BUDGET_ENFORCE is on."""
    reason = blocked(namespace)
    if reason:
        raise BudgetExceeded(reason)


def set_budget(namespace: str, monthly_usd: float | None, username: str) -> dict:
    """Set or (with None) remove a monthly limit. '*' is the whole system. Audited."""
    from core.auth import audit_log
    namespace = (namespace or "").strip()
    if namespace != GLOBAL:
        with get_db() as conn:
            if not conn.execute("SELECT 1 FROM namespaces WHERE slug = ?", (namespace,)).fetchone():
                raise ValueError("Unknown client")
    if monthly_usd is None:
        with get_db() as conn:
            conn.execute("DELETE FROM usage_budgets WHERE namespace = ?", (namespace,))
        audit_log("usage_budget_set", username=username, namespace=namespace, detail={"monthly_usd": None})
        return {"namespace": namespace, "monthly_usd": None}
    if isinstance(monthly_usd, bool) or not isinstance(monthly_usd, (int, float)) or not 0 < monthly_usd <= MAX_BUDGET_USD:
        raise ValueError(f"The limit must be a number above 0 and at most {MAX_BUDGET_USD}")
    with get_db() as conn:
        conn.execute(
            "INSERT INTO usage_budgets (namespace, monthly_usd, updated_by, updated_at) VALUES (?,?,?,?) "
            "ON CONFLICT(namespace) DO UPDATE SET monthly_usd=excluded.monthly_usd, updated_by=excluded.updated_by, updated_at=excluded.updated_at",
            (namespace, float(monthly_usd), username or "", _stamp(_now())))
    audit_log("usage_budget_set", username=username, namespace=namespace, detail={"monthly_usd": float(monthly_usd)})
    return {"namespace": namespace, "monthly_usd": float(monthly_usd)}


# ---- reporting -------------------------------------------------------------------------------------------------------

def summary(namespace: str | None = None, days: int = 30) -> dict:
    """Spend for the last `days` days: totals plus a split by day, model, source and agent (and by client when namespace is None)."""
    days = max(1, min(int(days), 365))
    since = _stamp(_now() - timedelta(days=days))
    where, args = "ts >= ?", [since]
    if namespace is not None:
        where, args = where + " AND namespace = ?", args + [namespace]

    def rows(sql: str, extra: tuple = ()):
        with get_db() as conn:
            return [dict(r) for r in conn.execute(sql, [*args, *extra]).fetchall()]

    agg = "COUNT(*) AS calls, COALESCE(SUM(tokens_in),0) AS tokens_in, COALESCE(SUM(tokens_out),0) AS tokens_out, ROUND(COALESCE(SUM(cost_usd),0), 4) AS cost_usd"
    out = {
        "days": days,
        "namespace": namespace,
        "total": rows(f"SELECT {agg} FROM llm_usage WHERE {where}")[0],
        "by_day": rows(f"SELECT substr(ts,1,10) AS day, {agg} FROM llm_usage WHERE {where} GROUP BY day ORDER BY day"),
        "by_model": rows(f"SELECT model, {agg} FROM llm_usage WHERE {where} GROUP BY model ORDER BY cost_usd DESC"),
        "by_source": rows(f"SELECT source, {agg} FROM llm_usage WHERE {where} GROUP BY source ORDER BY cost_usd DESC"),
        "by_agent": rows(f"SELECT agent, {agg} FROM llm_usage WHERE {where} AND agent != '' GROUP BY agent ORDER BY cost_usd DESC LIMIT 10"),
    }
    if namespace is None:
        out["by_namespace"] = rows(f"SELECT namespace, {agg} FROM llm_usage WHERE {where} GROUP BY namespace ORDER BY cost_usd DESC LIMIT 50")
    return out


# ---- alerts ----------------------------------------------------------------------------------------------------------

def _recipient() -> str:
    return (os.environ.get("USAGE_ALERT_EMAIL", "") or os.environ.get("NOTIFY_EMAIL", "")).strip()


def _claim(namespace: str, period: str, kind: str) -> bool:
    """Reserve the right to send this alert once. False when it was already sent."""
    with get_db() as conn:
        cur = conn.execute("INSERT OR IGNORE INTO usage_alerts (namespace, period, kind) VALUES (?,?,?)", (namespace, period, kind))
        return cur.rowcount == 1


def _send(subject: str, lines: list[str]) -> None:
    """Send on a background thread so a slow mail server can never hold up a run. Best effort."""
    def go():
        try:
            from core.notifications import _base_template, send_email
            body = "".join(f"<p>{html.escape(line)}</p>" for line in lines)
            send_email(_recipient(), subject, _base_template(title="Spending alert", body=body))
        except Exception as exc:
            logger.warning("Spending alert could not be sent: %s", exc)
    threading.Thread(target=go, daemon=True, name="usage-alert").start()


def _who(namespace: str) -> str:
    return "the whole system" if namespace == GLOBAL else f"client {namespace}"


def _after_record(namespace: str) -> None:
    if not alerts_on() or not _recipient():
        return
    now = time.monotonic()
    with _lock:
        if now - _last_alert_check.get(namespace, -1e9) < _THROTTLE_S:
            return
        _last_alert_check[namespace] = now
    for ns in ([namespace] if namespace else []) + [GLOBAL]:
        _check_limit_alert(ns)
        _check_spike_alert(ns)


def _check_limit_alert(ns: str) -> None:
    st = status(ns)
    if st["state"] not in ("warn", "limit"):
        return
    period, kind = _now().strftime("%Y-%m"), st["state"]
    if not _claim(ns, period, kind):
        return
    what = "has used its monthly spending limit" if kind == "limit" else f"has used {st['pct']:.0f}% of its monthly spending limit"
    extra = ("New model calls for it are now paused." if enforcing() else "Limits are not being enforced, so nothing was paused.") if kind == "limit" else ""
    _send(f"[FacykeOS] Spending {'limit reached' if kind == 'limit' else 'at ' + format(st['pct'], '.0f') + '%'}: {_who(ns)}",
          [f"{_who(ns).capitalize()} {what}.", f"Spent this month: ${st['spent_usd']:.2f} of ${st['limit_usd']:.2f} (estimate).", extra,
           "An admin can change the limit on the Observability page."])


def _check_spike_alert(ns: str) -> None:
    only = None if ns == GLOBAL else ns
    today = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    spent_today = _spent(_stamp(today), namespace=only)
    if spent_today < SPIKE_MIN_USD:
        return
    since = _stamp(today - timedelta(days=SPIKE_HISTORY_DAYS))
    before = _spent(since, _stamp(today), namespace=only)
    sql, args = "SELECT COUNT(DISTINCT substr(ts,1,10)) AS d FROM llm_usage WHERE ts >= ? AND ts < ?", [since, _stamp(today)]
    if only is not None:
        sql, args = sql + " AND namespace = ?", args + [only]
    with get_db() as conn:
        if conn.execute(sql, args).fetchone()["d"] < SPIKE_MIN_DAYS_OF_HISTORY:
            return
    normal = before / SPIKE_HISTORY_DAYS
    if spent_today < max(SPIKE_MIN_USD, SPIKE_FACTOR * normal):
        return
    day = today.strftime("%Y-%m-%d")
    if ns == GLOBAL:                  # one expensive client already explained the day: do not send a second mail for the same money
        with get_db() as conn:
            if conn.execute("SELECT 1 FROM usage_alerts WHERE kind='spike' AND period=? AND namespace != ?", (day, GLOBAL)).fetchone():
                return
    if not _claim(ns, day, "spike"):
        return
    _send(f"[FacykeOS] Unusual spending today: {_who(ns)}",
          [f"{_who(ns).capitalize()} has spent about ${spent_today:.2f} today, against a usual ${normal:.2f} a day over the last {SPIKE_HISTORY_DAYS} days (estimates).",
           "Look at the Observability page to see which agent or workflow is behind it."])
