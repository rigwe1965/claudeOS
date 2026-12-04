"""Client report routes: switch reports on per client, preview them, draft one now, and see what was drafted. Off unless CLIENT_REPORTS=true.

  GET  /api/v1/client-reports/settings              admin, operator  every client's settings and the master switch (works while off, so the page can say so)
  PUT  /api/v1/client-reports/settings/<namespace>  admin            {"enabled", "frequency": weekly|monthly, "send_day", "hour", "recipient"}; audited
  GET  /api/v1/client-reports/<namespace>/preview   admin, operator  what the next report would say; saves and sends nothing
  POST /api/v1/client-reports/<namespace>/generate  admin            draft the last complete period now and queue it on the Approvals page
  GET  /api/v1/client-reports                       admin, operator  ?namespace=&limit=  what was drafted and what became of it

Nothing here emails anything. An approved draft is sent by the approval gate (core/approvals.py); see core/client_reports.py.
"""
from flask import Blueprint, g, jsonify, request

from core import client_reports as cr
from core.api.limiter import limiter
from core.auth import require_auth, require_role, require_write

client_reports_bp = Blueprint("client_reports", __name__, url_prefix="/api/v1")


def _off():
    return None if cr.enabled() else (jsonify({"error": "Client reports are switched off (CLIENT_REPORTS)"}), 404)


def _err(exc: cr.ReportError):
    return jsonify({"error": str(exc)}), exc.status


@client_reports_bp.get("/client-reports/settings")
@require_auth
@require_role("admin", "operator")
@limiter.limit("30 per minute")
def settings_all():
    return jsonify({"enabled": cr.enabled(), "clients": cr.all_settings() if cr.enabled() else []})


@client_reports_bp.put("/client-reports/settings/<namespace>")
@require_auth
@require_role("admin")
@require_write
@limiter.limit("30 per minute")
def settings_put(namespace):
    if (off := _off()):
        return off
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Send a JSON object"}), 400
    try:
        return jsonify(cr.save_settings(namespace, body, g.username))
    except cr.ReportError as exc:
        return _err(exc)


@client_reports_bp.get("/client-reports/<namespace>/preview")
@require_auth
@require_role("admin", "operator")
@limiter.limit("30 per minute")
def preview(namespace):
    if (off := _off()):
        return off
    from core.database import get_db
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM namespaces WHERE slug = ?", (namespace,)).fetchone():
            return jsonify({"error": "Unknown client"}), 404
    return jsonify(cr.preview(namespace))


@client_reports_bp.post("/client-reports/<namespace>/generate")
@require_auth
@require_role("admin")
@require_write
@limiter.limit("10 per minute")
def generate(namespace):
    if (off := _off()):
        return off
    from core.database import get_db
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM namespaces WHERE slug = ?", (namespace,)).fetchone():
            return jsonify({"error": "Unknown client"}), 404
    try:
        return jsonify(cr.queue(namespace, g.username)), 202
    except cr.ReportError as exc:
        return _err(exc)


@client_reports_bp.get("/client-reports")
@require_auth
@require_role("admin", "operator")
@limiter.limit("60 per minute")
def reports_list():
    if (off := _off()):
        return off
    try:
        limit = int(request.args.get("limit", "30"))
    except ValueError:
        return jsonify({"error": "limit must be a number"}), 400
    return jsonify({"reports": cr.list_reports(request.args.get("namespace") or None, limit)})
