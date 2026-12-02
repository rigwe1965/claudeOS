"""Approval routes: see what agents want to do outside FacykeOS, and approve or deny it.

  GET  /api/v1/approvals                  admin, operator  list (?status=pending|executed|failed|denied|expired, ?namespace=)
  GET  /api/v1/approvals/<id>             admin, operator  one request, with the exact input
  POST /api/v1/approvals/<id>/approve     admin, operator  run the stored action once; body {"input_hash": "<what you saw>", "note": ""}
  POST /api/v1/approvals/<id>/deny        admin, operator  refuse it; body {"note": ""}

Clients, viewers and staff cannot see or decide anything here. The caller never supplies what to run: only the hash of what they
reviewed. See core/approvals.py for the guarantees.
"""
import re

from flask import Blueprint, g, jsonify, request

from core import approvals
from core.api.limiter import limiter
from core.auth import require_auth, require_role, require_write

approvals_bp = Blueprint("approvals", __name__, url_prefix="/api/v1")

_ID = re.compile(r"^[0-9a-f-]{36}$")
_STATUSES = {"pending", "executing", "executed", "failed", "denied", "expired"}


def _bad_id(aid):
    return None if _ID.match(aid or "") else (jsonify({"error": "Invalid approval id"}), 400)


@approvals_bp.get("/approvals")
@require_auth
@require_role("admin", "operator")
@limiter.limit("60 per minute")
def list_approvals():
    status = request.args.get("status") or None
    if status and status not in _STATUSES:
        return jsonify({"error": "Unknown status"}), 400
    try:
        limit = int(request.args.get("limit", 100))
    except ValueError:
        limit = 100
    rows = approvals.list_approvals(status, request.args.get("namespace") or None, limit)
    return jsonify({"approvals": rows, "counts": approvals.counts(), "ttl_hours": approvals.ttl_hours()})


@approvals_bp.get("/approvals/<aid>")
@require_auth
@require_role("admin", "operator")
@limiter.limit("60 per minute")
def get_approval(aid):
    bad = _bad_id(aid)
    if bad:
        return bad
    row = approvals.get(aid)
    return (jsonify(row), 200) if row else (jsonify({"error": "Approval request not found"}), 404)


def _decide(aid, approve):
    bad = _bad_id(aid)
    if bad:
        return bad
    body = request.get_json(silent=True) or {}
    try:
        row = approvals.decide(aid, approve, username=g.username, user_id=g.user_id, note=str(body.get("note") or ""),
                               seen_hash=str(body.get("input_hash") or ""), ip=request.remote_addr or "")
    except approvals.ApprovalError as exc:
        return jsonify({"error": str(exc)}), exc.status_code
    return jsonify(row)


@approvals_bp.post("/approvals/<aid>/approve")
@require_auth
@require_role("admin", "operator")
@require_write
@limiter.limit("20 per minute")
def approve(aid):
    return _decide(aid, True)


@approvals_bp.post("/approvals/<aid>/deny")
@require_auth
@require_role("admin", "operator")
@require_write
@limiter.limit("20 per minute")
def deny(aid):
    return _decide(aid, False)
