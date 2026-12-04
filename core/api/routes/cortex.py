"""Cortex routes: see what the proactive layer noticed, and answer it. Nothing here makes an agent or connector do anything.

  GET  /api/v1/cortex/status                    admin, operator  on/off, budget used today, counts, last cycle
  GET  /api/v1/cortex/insights                  admin, operator  list (?status=new|acknowledged|dismissed|resolved, ?namespace=)
  POST /api/v1/cortex/insights/<id>/acknowledge admin, operator  "seen, I am on it"
  POST /api/v1/cortex/insights/<id>/dismiss     admin, operator  "not a problem"; stays quiet for CORTEX_RESURFACE_H hours
  POST /api/v1/cortex/run                       admin            body {"dry_run": true (default)}; false needs CORTEX_ENABLED=true
  POST /api/v1/cortex/digest                    admin            body {"dry_run": true (default)}; shows the email text; false needs CORTEX_DIGEST=true

Clients, viewers and staff see nothing here. See cortex/brain.py for the guarantees.
"""
import re

from flask import Blueprint, g, jsonify, request

from core.api.limiter import limiter
from core.auth import require_auth, require_role, require_write
from cortex import brain, digest

cortex_bp = Blueprint("cortex", __name__, url_prefix="/api/v1")

_ID = re.compile(r"^[0-9a-f-]{36}$")
_STATUSES = {"new", "acknowledged", "dismissed", "resolved"}


@cortex_bp.get("/cortex/status")
@require_auth
@require_role("admin", "operator")
@limiter.limit("60 per minute")
def cortex_status():
    return jsonify(brain.status())


@cortex_bp.get("/cortex/insights")
@require_auth
@require_role("admin", "operator")
@limiter.limit("60 per minute")
def cortex_insights():
    status = request.args.get("status") or None
    if status and status not in _STATUSES:
        return jsonify({"error": "Unknown status"}), 400
    try:
        limit = int(request.args.get("limit", 100))
    except ValueError:
        limit = 100
    return jsonify({"insights": brain.list_insights(status, request.args.get("namespace") or None, limit)})


def _decide(insight_id, new_status):
    if not _ID.match(insight_id or ""):
        return jsonify({"error": "Invalid insight id"}), 400
    row = brain.decide(insight_id, new_status, g.username)
    return (jsonify(row), 200) if row else (jsonify({"error": "Insight not found or already closed"}), 404)


@cortex_bp.post("/cortex/insights/<insight_id>/acknowledge")
@require_auth
@require_role("admin", "operator")
@require_write
@limiter.limit("60 per minute")
def acknowledge(insight_id):
    return _decide(insight_id, "acknowledged")


@cortex_bp.post("/cortex/insights/<insight_id>/dismiss")
@require_auth
@require_role("admin", "operator")
@require_write
@limiter.limit("60 per minute")
def dismiss(insight_id):
    return _decide(insight_id, "dismissed")


@cortex_bp.post("/cortex/run")
@require_auth
@require_role("admin")
@require_write
@limiter.limit("6 per minute")
def run_now():
    body = request.get_json(silent=True) or {}
    dry_run = body.get("dry_run", True) is not False        # anything but an explicit false is a dry run
    result = brain.run_cycle(dry_run=dry_run)
    return (jsonify(result), 200) if result.get("ran") else (jsonify(result), 409)


@cortex_bp.post("/cortex/digest")
@require_auth
@require_role("admin")
@require_write
@limiter.limit("6 per minute")
def run_digest():
    body = request.get_json(silent=True) or {}
    dry_run = body.get("dry_run", True) is not False        # anything but an explicit false is a dry run
    return jsonify(digest.run_digest(dry_run=dry_run))
