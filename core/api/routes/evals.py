"""Agent eval routes: run an agent's saved test questions and see how it scored. Off unless AGENT_EVALS=true.

  GET  /api/v1/evals/agents       admin, operator  the agents that have cases, their latest result, and the switches (works while off, so the page can say so)
  GET  /api/v1/evals/estimate     admin, operator  ?agent=&cases=a,b  the most a run could cost
  POST /api/v1/evals/runs         admin            {"agent": ..., "cases": [...]?, "confirm": true}  starts a run; returns {"run_id"} straight away
  GET  /api/v1/evals/runs         admin, operator  ?agent=&limit=
  GET  /api/v1/evals/runs/<id>    admin, operator  the run, every case's result, and the comparison with the run before

A run makes real model calls (shown as source "agent_eval" in the usage ledger). See agents/evals.py for the guarantees.
"""
from flask import Blueprint, g, jsonify, request

from agents import evals
from core.api.limiter import limiter
from core.auth import audit_log, require_auth, require_role, require_write

evals_bp = Blueprint("evals", __name__, url_prefix="/api/v1")


def _refuse(exc: evals.EvalRefused):
    return jsonify({"error": str(exc)}), exc.status


def _off():
    return None if evals.enabled() else (jsonify({"error": "Agent evals are switched off (AGENT_EVALS)"}), 404)


def _case_list(raw) -> list | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        raw = [c for c in raw.split(",") if c.strip()]
    if not isinstance(raw, list) or not all(isinstance(c, str) for c in raw):
        raise evals.EvalRefused("`cases` must be a list of case ids", 400)
    return [c.strip() for c in raw] or None


@evals_bp.get("/evals/agents")
@require_auth
@require_role("admin", "operator")
@limiter.limit("30 per minute")
def evals_agents():
    return jsonify({"settings": evals.settings(), "agents": evals.agent_overview() if evals.enabled() else []})


@evals_bp.get("/evals/estimate")
@require_auth
@require_role("admin", "operator")
@limiter.limit("30 per minute")
def evals_estimate():
    if (off := _off()):
        return off
    try:
        return jsonify(evals.estimate(request.args.get("agent", ""), _case_list(request.args.get("cases"))))
    except evals.EvalRefused as exc:
        return _refuse(exc)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@evals_bp.post("/evals/runs")
@require_auth
@require_role("admin")
@require_write
@limiter.limit("6 per minute")
def evals_start():
    if (off := _off()):
        return off
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("agent"), str):
        return jsonify({"error": 'Send {"agent": "<name>", "confirm": true}'}), 400
    try:
        cases = _case_list(body.get("cases"))
        est = evals.estimate(body["agent"], cases)
        if body.get("confirm") is not True:
            return jsonify({"error": "This run makes real model calls. Send confirm: true to start it.", "estimate": est}), 400
        run_id = evals.start(body["agent"], cases, started_by=g.username)
    except evals.EvalRefused as exc:
        return _refuse(exc)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    audit_log("agent_eval_started", username=g.username, namespace="evals", detail={"agent": body["agent"], "cases": est["cases"], "run": run_id})
    return jsonify({"run_id": run_id, "estimate": est}), 202


@evals_bp.get("/evals/runs")
@require_auth
@require_role("admin", "operator")
@limiter.limit("60 per minute")
def evals_runs():
    if (off := _off()):
        return off
    try:
        limit = int(request.args.get("limit", "20"))
    except ValueError:
        return jsonify({"error": "limit must be a number"}), 400
    return jsonify({"runs": evals.list_runs(request.args.get("agent") or None, limit)})


@evals_bp.get("/evals/runs/<run_id>")
@require_auth
@require_role("admin", "operator")
@limiter.limit("120 per minute")
def evals_run(run_id):
    if (off := _off()):
        return off
    run = evals.get_run(run_id)
    return (jsonify(run), 200) if run else (jsonify({"error": "Not found"}), 404)
