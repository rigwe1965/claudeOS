"""Usage routes: what the model calls cost, and the monthly limits. Nothing here makes an agent do anything.

  GET /api/v1/usage/summary             admin, operator, client, viewer  last N days (?days=, ?namespace= for admin/operator). Clients see only their own
  GET /api/v1/usage/budgets             admin, operator                  every client with a limit or spend this month, plus the system-wide limit and the switches
  PUT /api/v1/usage/budgets/<namespace> admin                            body {"monthly_usd": number | null}; null removes the limit; '*' is the whole system; audited

Limits only stop anything when USAGE_BUDGET_ENFORCE=true; until then they are shown and (with USAGE_ALERTS) mailed, never enforced.
See core/usage.py for the guarantees.
"""
from flask import Blueprint, g, jsonify, request

from core import usage
from core.api.limiter import limiter
from core.auth import effective_namespace, require_auth, require_role, require_write
from core.database import get_db

usage_bp = Blueprint("usage", __name__, url_prefix="/api/v1")


@usage_bp.get("/usage/summary")
@require_auth
@limiter.limit("60 per minute")
def usage_summary():
    try:
        days = int(request.args.get("days", "30"))
    except ValueError:
        return jsonify({"error": "days must be a number"}), 400
    ns = effective_namespace(request.args.get("namespace") or None)      # clients and viewers are always held to their own client
    body = usage.summary(ns, days)
    if ns:
        body["budget"] = usage.status(ns)
    return jsonify(body)


@usage_bp.get("/usage/budgets")
@require_auth
@require_role("admin", "operator")
@limiter.limit("30 per minute")
def usage_budgets():
    have = usage.limits()
    with get_db() as conn:
        slugs = [r["slug"] for r in conn.execute("SELECT slug FROM namespaces ORDER BY slug").fetchall()]
    clients = [usage.status(slug, have) for slug in slugs]
    clients = [c for c in clients if c["limit_usd"] or c["spent_usd"]]
    clients.sort(key=lambda c: (c["pct"] is None, -(c["pct"] or 0), -c["spent_usd"]))
    return jsonify({"settings": usage.settings(), "system": usage.status(usage.GLOBAL, have), "clients": clients})


@usage_bp.put("/usage/budgets/<namespace>")
@require_auth
@require_role("admin")
@require_write
@limiter.limit("30 per minute")
def put_budget(namespace):
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or "monthly_usd" not in body:
        return jsonify({"error": 'Send {"monthly_usd": a number, or null to remove the limit}'}), 400
    try:
        return jsonify(usage.set_budget(namespace, body["monthly_usd"], g.username))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
