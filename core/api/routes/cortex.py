"""Cortex routes: see what the proactive layer noticed, and answer it. Nothing here makes an agent or connector do anything.

  GET  /api/v1/cortex/status                    admin, operator  on/off, budget used today, counts, last cycle
  GET  /api/v1/cortex/insights                  admin, operator  list (?status=new|acknowledged|dismissed|resolved, ?namespace=)
  POST /api/v1/cortex/insights/<id>/acknowledge admin, operator  "seen, I am on it"
  POST /api/v1/cortex/insights/<id>/dismiss     admin, operator  "not a problem"; stays quiet for CORTEX_RESURFACE_H hours
  POST /api/v1/cortex/run                       admin            body {"dry_run": true (default)}; false needs CORTEX_ENABLED=true
  POST /api/v1/cortex/digest                    admin            body {"dry_run": true (default)}; shows the email text; false needs CORTEX_DIGEST=true
  GET  /api/v1/cortex/profiles                  admin, operator  every client with its goal, muted types and minimum severity
  PUT  /api/v1/cortex/profiles/<namespace>      admin, operator  body {"goals", "muted_kinds", "min_severity"}; audited
  GET  /api/v1/cortex/suggestions               admin, operator  types people nearly always dismiss, with a prompt to mute (never applied by itself)
  GET  /api/v1/cortex/health                    admin, operator  is Cortex looking on schedule, what it queued and how people decided, who is close to earning autonomy
  GET  /api/v1/cortex/autonomy                  admin, operator  what each client has earned, who is opted in, what Cortex did alone
  PUT  /api/v1/cortex/autonomy/<namespace>      admin            body {"pause_workflow": true|false}; opting in is refused until earned; audited
  POST /api/v1/cortex/autonomy/<id>/undo        admin, operator  switch the workflow back on; Cortex never acts alone on it again

Clients, viewers and staff see nothing here. See cortex/brain.py for the guarantees.
"""
import re

from flask import Blueprint, g, jsonify, request

from core.api.limiter import limiter
from core.auth import require_auth, require_role, require_write
from cortex import autonomy, brain, digest, health, profiles

cortex_bp = Blueprint("cortex", __name__, url_prefix="/api/v1")

_ID = re.compile(r"^[0-9a-f-]{36}$")
_STATUSES = {"new", "acknowledged", "dismissed", "resolved"}


@cortex_bp.get("/cortex/status")
@require_auth
@require_role("admin", "operator")
@limiter.limit("60 per minute")
def cortex_status():
    return jsonify(brain.status())


@cortex_bp.get("/cortex/health")
@require_auth
@require_role("admin", "operator")
@limiter.limit("30 per minute")
def cortex_health():
    return jsonify(health.snapshot())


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


@cortex_bp.get("/cortex/profiles")
@require_auth
@require_role("admin", "operator")
@limiter.limit("60 per minute")
def list_profiles():
    return jsonify({"profiles": profiles.list_clients(), "kinds": list(profiles.KINDS), "severities": list(profiles.SEVERITIES),
                    "goals_cap": profiles.GOALS_CAP})


@cortex_bp.put("/cortex/profiles/<namespace>")
@require_auth
@require_role("admin", "operator")
@require_write
@limiter.limit("30 per minute")
def put_profile(namespace):
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({"error": "Send a JSON object"}), 400
    muted = body.get("muted_kinds", [])
    if not isinstance(muted, list) or not isinstance(body.get("goals", ""), str):
        return jsonify({"error": "goals must be text and muted_kinds a list"}), 400
    try:
        row = profiles.set_profile(namespace, body.get("goals", ""), muted, body.get("min_severity", "low"), g.username)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    return (jsonify(row), 200) if row else (jsonify({"error": "Unknown client"}), 404)


@cortex_bp.get("/cortex/suggestions")
@require_auth
@require_role("admin", "operator")
@limiter.limit("60 per minute")
def list_suggestions():
    return jsonify({"suggestions": profiles.suggestions()})


@cortex_bp.get("/cortex/autonomy")
@require_auth
@require_role("admin", "operator")
@limiter.limit("60 per minute")
def get_autonomy():
    return jsonify(autonomy.overview())


@cortex_bp.put("/cortex/autonomy/<namespace>")
@require_auth
@require_role("admin")
@require_write
@limiter.limit("30 per minute")
def put_autonomy(namespace):
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("pause_workflow"), bool):
        return jsonify({"error": 'Send {"pause_workflow": true or false}'}), 400
    try:
        return jsonify(autonomy.set_optin(namespace, "pause_workflow", body["pause_workflow"], g.username))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 409


@cortex_bp.post("/cortex/autonomy/<action_id>/undo")
@require_auth
@require_role("admin", "operator")
@require_write
@limiter.limit("30 per minute")
def undo_autonomy(action_id):
    if not _ID.match(action_id):
        return jsonify({"error": "Not found"}), 404
    row = autonomy.undo(action_id, g.username)
    return (jsonify(row), 200) if row else (jsonify({"error": "Not found or already undone"}), 404)
