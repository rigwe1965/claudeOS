"""Approval routes: see what agents want to do outside FacykeOS, and approve or deny it.

  GET  /api/v1/approvals                  admin, operator  list (?status=pending|executed|failed|denied|expired, ?namespace=)
  GET  /api/v1/approvals/<id>             admin, operator  one request, with the exact input
  POST /api/v1/approvals/<id>/approve     admin, operator  run the stored action once; body {"input_hash": "<what you saw>", "note": ""}
  POST /api/v1/approvals/<id>/deny        admin, operator  refuse it; body {"note": ""}

Clients, viewers and staff cannot see or decide anything here. The caller never supplies what to run: only the hash of what they
reviewed. See core/approvals.py for the guarantees.
"""
import json
import re
from html import escape as html_escape

from flask import Blueprint, current_app, g, jsonify, request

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


# ── Email link (core/approval_links.py). Public: the signed token is the credential. Off unless APPROVAL_EMAIL_LINKS. ──────────
# GET only shows the request; only the POST button decides, so a mail scanner or link preview cannot approve.

_LINK_CSP = "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"


def _page(title: str, body_html: str, status: int = 200):
    html = (f"<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<meta name='robots' content='noindex'><title>{_esc(title)}</title><style>"
            "body{font-family:system-ui,sans-serif;max-width:640px;margin:32px auto;padding:0 16px;color:#111}"
            "pre{background:#f3f4f6;padding:12px;border-radius:6px;white-space:pre-wrap;word-break:break-word}"
            "button{padding:10px 18px;border:0;border-radius:6px;font-size:1rem;cursor:pointer;margin-right:8px}"
            ".ok{background:#407E3C;color:#fff}.no{background:#e5e7eb}td{padding:4px 12px 4px 0;vertical-align:top}"
            f"</style></head><body><h2>{_esc(title)}</h2>{body_html}</body></html>")
    resp = current_app.response_class(html, status=status, mimetype="text/html")
    resp.headers["Content-Security-Policy"] = _LINK_CSP
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _esc(x) -> str:
    return html_escape(str(x), quote=True)


def _link_row(token):
    """(approval_id, row) for a genuine token, else None. A disabled feature looks the same as a bad link."""
    from core import approval_links
    return approval_links.check_token(token) if approval_links.enabled() else None


@approvals_bp.get("/approvals/link/<token>")
@limiter.limit("30 per minute")
def link_view(token):
    found = _link_row(token)
    if not found:
        return _page("Link not valid", "<p>This link is not valid, has expired or is switched off. Sign in to FacykeOS and open Approvals.</p>", 404)
    aid, row = found
    rows = (f"<table><tr><td>From</td><td>{_esc(row['agent_name'] or 'an agent')}</td></tr>"
            f"<tr><td>Tool</td><td>{_esc(row['tool_name'])}</td></tr><tr><td>Workspace</td><td>{_esc(row['namespace'])}</td></tr>"
            f"<tr><td>Expires</td><td>{_esc(row['expires_at'])} (UTC)</td></tr></table>")
    if row["status"] != "pending":
        return _page("Already handled", rows + f"<p>This request is <strong>{_esc(row['status'])}</strong>. Nothing more can be done with it.</p>")
    shown = json.dumps(row["tool_input"], indent=2, ensure_ascii=False, sort_keys=True)
    body = (rows + "<p>This is exactly what will run if you approve:</p>" + f"<pre>{_esc(shown)}</pre>"
            f"<form method='post' action='/api/v1/approvals/link/{_esc(token)}/approve' style='display:inline'>"
            "<button class='ok' type='submit'>Approve and run once</button></form>"
            f"<form method='post' action='/api/v1/approvals/link/{_esc(token)}/deny' style='display:inline'>"
            "<button class='no' type='submit'>Deny</button></form>")
    return _page("Approve this action?", body)


@approvals_bp.post("/approvals/link/<token>/<decision>")
@limiter.limit("10 per minute")
def link_decide(token, decision):
    if decision not in ("approve", "deny"):
        return _page("Link not valid", "<p>Not found.</p>", 404)
    found = _link_row(token)
    if not found:
        return _page("Link not valid", "<p>This link is not valid, has expired or is switched off.</p>", 404)
    aid, row = found
    who = f"email-link ({approvals.notify_recipient() or 'owner'})"[:100]
    try:
        out = approvals.decide(aid, decision == "approve", username=who, user_id=None, note="decided from the email link",
                               seen_hash=row["input_hash"], ip=request.remote_addr or "")
    except approvals.ApprovalError as exc:
        return _page("Not done", f"<p>{_esc(exc)}</p>", exc.status_code)
    msg = {"executed": "Approved and run once.", "failed": "Approved, but the action failed.", "denied": "Denied. Nothing was run."}.get(
        out["status"], out["status"])
    detail = f"<pre>{_esc(out.get('result_text') or '')}</pre>" if out.get("result_text") else ""
    return _page(msg, detail or "<p>You can close this page.</p>")
