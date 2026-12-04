"""Agent evals: saved test questions per agent, run on demand, scored by plain checks, compared with the last run.

Why: change an agent's prompt, model or skill and you want to know whether it got worse before a client finds out.
Each agent can have a file agents/eval_cases/<agent>.yaml with cases (a prompt and checks on the answer). A run sends every prompt to
the agent's model once and checks the answers; the next run is compared with the one before it (what broke, what was fixed).

Safety, by design:
  - OFF unless AGENT_EVALS=true. Nothing runs by itself: no schedule, no trigger, only an admin clicking Run (or the API).
  - Manual cost control: the cost ceiling is shown first and a run needs confirm=true; EVALS_MAX_CASES_PER_RUN and EVALS_MAX_CASES_PER_DAY cap it.
  - Every call is metered in the usage ledger (namespace "evals", source "agent_eval") and respects the spending limits: a reached limit
    stops the run. A model failure marks that one case "error"; it never raises.
  - No tools, no memory, no client data: an eval call is one plain model call with the agent's system prompt. It never writes to
    agent_runs, memory, outputs or any client workspace, never sends anything, and never triggers the live quality judge.
  - Checks are plain text rules (contains, not_contains, regex, length), so grading costs nothing and is repeatable.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
from pathlib import Path

import yaml

from core import usage
from core.database import get_db
from core.utils import new_id, utcnow_str

logger = logging.getLogger("claudeos.agents.evals")

CASES_DIR = Path(__file__).parent / "eval_cases"
NAMESPACE = "evals"                      # the ledger bucket for eval spend (not a client workspace)
SOURCE = "agent_eval"
CHECK_TYPES = ("contains", "contains_any", "not_contains", "regex", "not_regex", "min_chars", "max_chars")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_KEEP_RUNS = 200
_STALE_MIN = 30                          # a "running" run older than this is treated as dead
_OUTPUT_KEEP = 6000
_run_lock = threading.Lock()


class EvalRefused(Exception):
    """A run (or read) that must not happen, with the HTTP status the API should answer."""
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---- switches --------------------------------------------------------------------------------------------------------

def _flag(raw: str) -> bool:
    return raw.strip().lower() in ("1", "true", "yes", "on")


def enabled() -> bool:
    return _flag(os.environ.get("AGENT_EVALS", "false"))


def _bounded(raw: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(raw)))
    except ValueError:
        return default


def max_cases_per_run() -> int:
    return _bounded(os.environ.get("EVALS_MAX_CASES_PER_RUN", "25"), 25, 1, 200)


def max_cases_per_day() -> int:
    return _bounded(os.environ.get("EVALS_MAX_CASES_PER_DAY", "100"), 100, 1, 5000)


def settings() -> dict:
    return {"enabled": enabled(), "max_cases_per_run": max_cases_per_run(), "max_cases_per_day": max_cases_per_day()}


# ---- cases -----------------------------------------------------------------------------------------------------------

def _validate_check(chk, where: str) -> dict:
    if not isinstance(chk, dict) or chk.get("type") not in CHECK_TYPES:
        raise ValueError(f"{where}: a check needs a type, one of {', '.join(CHECK_TYPES)}")
    kind = chk["type"]
    if kind in ("contains", "contains_any", "not_contains"):
        vals = chk.get("values")
        if not isinstance(vals, list) or not vals or len(vals) > 20 or not all(isinstance(v, str) and 0 < len(v) <= 200 for v in vals):
            raise ValueError(f"{where}: '{kind}' needs a list of 1 to 20 texts (each up to 200 characters) under `values`")
        return {"type": kind, "values": vals}
    if kind in ("regex", "not_regex"):
        pat = chk.get("value")
        if not isinstance(pat, str) or not 0 < len(pat) <= 200:
            raise ValueError(f"{where}: '{kind}' needs a pattern (up to 200 characters) under `value`")
        try:
            re.compile(pat)
        except re.error as exc:
            raise ValueError(f"{where}: the pattern is not valid ({exc})")
        return {"type": kind, "value": pat}
    n = chk.get("value")
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= 100000:
        raise ValueError(f"{where}: '{kind}' needs a whole number from 1 to 100000 under `value`")
    return {"type": kind, "value": n}


def _validate_case(case, agent: str) -> dict:
    if not isinstance(case, dict):
        raise ValueError(f"{agent}: each case must be a mapping")
    cid = case.get("id")
    if not isinstance(cid, str) or not _ID_RE.match(cid):
        raise ValueError(f"{agent}: a case id must be lowercase letters, digits, - or _ (got {cid!r})")
    where = f"{agent}/{cid}"
    prompt = case.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000:
        raise ValueError(f"{where}: `prompt` must be text of 1 to 4000 characters")
    checks = case.get("checks")
    if not isinstance(checks, list) or not checks or len(checks) > 10:
        raise ValueError(f"{where}: `checks` must be a list of 1 to 10 checks")
    max_tokens = case.get("max_tokens", 1024)
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or not 64 <= max_tokens <= 4096:
        raise ValueError(f"{where}: `max_tokens` must be a whole number from 64 to 4096")
    return {"id": cid, "prompt": prompt, "checks": [_validate_check(c, where) for c in checks], "max_tokens": max_tokens,
            "description": str(case.get("description") or "")[:300]}


def _path_for(agent: str) -> Path:
    if not re.match(r"^[a-z0-9][a-z0-9-]{0,63}$", agent or ""):
        raise EvalRefused("Unknown agent", 404)
    return CASES_DIR / f"{agent}.yaml"


def load_cases(agent: str) -> list[dict]:
    """The validated cases for an agent. Raises ValueError for a bad file, EvalRefused(404) when there are none."""
    path = _path_for(agent)
    if not path.is_file():
        raise EvalRefused(f"No eval cases for {agent}", 404)
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"{agent}: the file has no cases")
    out = [_validate_case(c, agent) for c in cases]
    ids = [c["id"] for c in out]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{agent}: case ids must be unique")
    return out


def agents_with_cases() -> list[str]:
    return sorted(p.stem for p in CASES_DIR.glob("*.yaml")) if CASES_DIR.is_dir() else []


# ---- grading ---------------------------------------------------------------------------------------------------------

def run_checks(text: str, checks: list[dict]) -> list[str]:
    """The checks that did not hold, as short plain sentences. Empty means the answer passed."""
    text = text or ""
    low = text.lower()
    scan = text[:20000]                  # a pattern never runs over more than this
    failures: list[str] = []
    for chk in checks:
        kind = chk["type"]
        if kind == "contains":
            missing = [v for v in chk["values"] if v.lower() not in low]
            if missing:
                failures.append("missing: " + ", ".join(repr(v) for v in missing))
        elif kind == "contains_any":
            if not any(v.lower() in low for v in chk["values"]):
                failures.append("none of: " + ", ".join(repr(v) for v in chk["values"]))
        elif kind == "not_contains":
            found = [v for v in chk["values"] if v.lower() in low]
            if found:
                failures.append("should not contain: " + ", ".join(repr(v) for v in found))
        elif kind == "regex":
            if not re.search(chk["value"], scan, re.I | re.M):
                failures.append(f"no match for pattern {chk['value']!r}")
        elif kind == "not_regex":
            if re.search(chk["value"], scan, re.I | re.M):
                failures.append(f"should not match pattern {chk['value']!r}")
        elif kind == "min_chars":
            if len(text) < chk["value"]:
                failures.append(f"shorter than {chk['value']} characters ({len(text)})")
        elif kind == "max_chars":
            if len(text) > chk["value"]:
                failures.append(f"longer than {chk['value']} characters ({len(text)})")
    return failures


# ---- running ---------------------------------------------------------------------------------------------------------

def _get_client():
    from agents import executor
    return executor._get_client()


def _agent_and_model(agent_name: str):
    from agents import registry
    from core.models import resolve_model
    agent = registry.get_by_name(agent_name)
    if not agent or not agent.enabled:
        raise EvalRefused(f"Agent not found or disabled: {agent_name}", 404)
    return agent, resolve_model(agent.model)


def _fingerprint(agent, model: str) -> str:
    raw = json.dumps([agent.system_prompt, model, agent.temperature, agent.max_tokens], sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _select(cases: list[dict], case_ids) -> list[dict]:
    if not case_ids:
        return cases
    wanted = list(dict.fromkeys(case_ids))
    by_id = {c["id"]: c for c in cases}
    unknown = [c for c in wanted if c not in by_id]
    if unknown:
        raise EvalRefused("Unknown case: " + ", ".join(str(u)[:60] for u in unknown), 404)
    return [by_id[c] for c in wanted]


def estimate(agent_name: str, case_ids=None) -> dict:
    """What a run could cost at most: every answer at its token limit. The real cost is usually well under it."""
    agent, model = _agent_and_model(agent_name)
    cases = _select(load_cases(agent_name), case_ids)
    total = 0.0
    for c in cases:
        tokens_in = (len(agent.system_prompt or "") + len(c["prompt"]) + 200) // 3
        total += usage.cost_of(model, tokens_in, min(c["max_tokens"], agent.max_tokens or c["max_tokens"]), 0, 0)
    return {"agent": agent_name, "model": model, "cases": len(cases), "max_cost_usd": round(total, 4)}


def _cases_today() -> int:
    with get_db() as conn:
        return conn.execute("SELECT COUNT(*) FROM eval_results WHERE created_at >= ?", (utcnow_str()[:10] + "T00:00:00Z",)).fetchone()[0]


def _running() -> bool:
    with get_db() as conn:
        conn.execute("UPDATE eval_runs SET status='failed', finished_at=?, note='the server stopped before it finished' "
                     "WHERE status='running' AND started_at < strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?)", (utcnow_str(), f"-{_STALE_MIN} minutes"))
        return conn.execute("SELECT 1 FROM eval_runs WHERE status='running' LIMIT 1").fetchone() is not None


def start(agent_name: str, case_ids=None, started_by: str = "", background: bool = True) -> str:
    """Begin a run and return its id. Raises EvalRefused when it must not run. background=False waits for it (tests)."""
    if not enabled():
        raise EvalRefused("Agent evals are switched off (AGENT_EVALS)", 404)
    agent, model = _agent_and_model(agent_name)
    cases = _select(load_cases(agent_name), case_ids)
    if len(cases) > max_cases_per_run():
        raise EvalRefused(f"That is {len(cases)} cases; the limit per run is {max_cases_per_run()} (EVALS_MAX_CASES_PER_RUN)", 400)
    with _run_lock:
        if _running():
            raise EvalRefused("An eval run is already in progress. Wait for it to finish.", 409)
        if _cases_today() + len(cases) > max_cases_per_day():
            raise EvalRefused(f"The daily limit of {max_cases_per_day()} eval cases would be passed (EVALS_MAX_CASES_PER_DAY)", 429)
        reason = usage.blocked(NAMESPACE)
        if reason:
            raise EvalRefused(reason, 409)
        run_id = new_id()
        with get_db() as conn:
            conn.execute("INSERT INTO eval_runs (id, agent, agent_hash, model, status, total, started_by, started_at) VALUES (?,?,?,?,?,?,?,?)",
                         (run_id, agent_name, _fingerprint(agent, model), model, "running", len(cases), (started_by or "")[:80], utcnow_str()))
            conn.execute("DELETE FROM eval_results WHERE run_id IN (SELECT id FROM eval_runs ORDER BY started_at DESC LIMIT -1 OFFSET ?)", (_KEEP_RUNS,))
            conn.execute("DELETE FROM eval_runs WHERE id IN (SELECT id FROM eval_runs ORDER BY started_at DESC LIMIT -1 OFFSET ?)", (_KEEP_RUNS,))
    if background:
        threading.Thread(target=_execute, args=(run_id, agent, model, cases), daemon=True, name="agent-evals").start()
    else:
        _execute(run_id, agent, model, cases)
    return run_id


def _extract_text(response) -> str:
    for block in (getattr(response, "content", None) or []):
        if getattr(block, "type", None) == "text":
            return getattr(block, "text", "") or ""
    first = (getattr(response, "content", None) or [None])[0]
    return getattr(first, "text", "") or ""


def _save_result(run_id, case_id, status, failures=(), output="", tokens_in=0, tokens_out=0, cost=0.0, latency_ms=0, error="") -> None:
    with get_db() as conn:
        conn.execute("INSERT INTO eval_results (id, run_id, case_id, status, failures, output, tokens_in, tokens_out, cost_usd, latency_ms, error, created_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (new_id(), run_id, case_id, status, json.dumps(list(failures)), (output or "")[:_OUTPUT_KEEP], int(tokens_in), int(tokens_out),
                      float(cost), int(latency_ms), (error or "")[:500], utcnow_str()))


def _execute(run_id: str, agent, model: str, cases: list[dict]) -> None:
    """Runs one case after another. Never raises: whatever goes wrong ends up on the run's record."""
    status, note = "done", ""
    try:
        from agents import executor
        system = executor._build_system_blocks(agent.system_prompt, "", NAMESPACE, {})
        client = _get_client()
        stop_reason = ""
        for case in cases:
            if stop_reason:
                _save_result(run_id, case["id"], "skipped", error=stop_reason)
                continue
            try:
                usage.check(NAMESPACE)
            except usage.BudgetExceeded as exc:
                stop_reason, status = str(exc), "stopped"
                _save_result(run_id, case["id"], "skipped", error=stop_reason)
                continue
            started = time.monotonic()
            try:
                response = client.messages.create(
                    model=model, max_tokens=min(case["max_tokens"], agent.max_tokens or case["max_tokens"]), system=system,
                    messages=[{"role": "user", "content": case["prompt"]}], timeout=60.0)
                usage.record_response(response, namespace=NAMESPACE, source=SOURCE, model=model, agent=agent.name, run_id=run_id)
            except Exception as exc:
                _save_result(run_id, case["id"], "error", latency_ms=(time.monotonic() - started) * 1000, error=executor._sanitize_error(exc))
                continue
            text = _extract_text(response)
            u = getattr(response, "usage", None)
            tin, tout = usage._n(getattr(u, "input_tokens", 0)), usage._n(getattr(u, "output_tokens", 0))
            cost = usage.cost_of(getattr(response, "model", None) if isinstance(getattr(response, "model", None), str) else model, tin, tout,
                                 usage._n(getattr(u, "cache_read_input_tokens", 0)), usage._n(getattr(u, "cache_creation_input_tokens", 0)))
            failures = run_checks(text, case["checks"])
            _save_result(run_id, case["id"], "fail" if failures else "pass", failures, text, tin, tout, cost, (time.monotonic() - started) * 1000)
    except Exception as exc:
        logger.exception("Eval run %s crashed", run_id[:8])
        status, note = "failed", f"stopped by an error: {type(exc).__name__}"
    finally:
        _finish(run_id, status, note)


def _finish(run_id: str, status: str, note: str) -> None:
    try:
        with get_db() as conn:
            row = conn.execute(
                "SELECT SUM(status='pass') p, SUM(status='fail') f, SUM(status='error') e, SUM(status='skipped') s, COALESCE(SUM(cost_usd),0) c "
                "FROM eval_results WHERE run_id=?", (run_id,)).fetchone()
            conn.execute("UPDATE eval_runs SET status=?, passed=?, failed=?, errors=?, skipped=?, cost_usd=?, finished_at=?, note=? WHERE id=?",
                         (status, row["p"] or 0, row["f"] or 0, row["e"] or 0, row["s"] or 0, round(row["c"], 6), utcnow_str(), note, run_id))
    except Exception:
        logger.exception("Could not finish eval run %s", run_id[:8])


# ---- reading ---------------------------------------------------------------------------------------------------------

def _rate(run: dict) -> float | None:
    graded = (run.get("passed") or 0) + (run.get("failed") or 0)
    return round(100.0 * run["passed"] / graded, 1) if graded else None


def list_runs(agent: str | None = None, limit: int = 20) -> list[dict]:
    limit = max(1, min(int(limit), 100))
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM eval_runs WHERE (? IS NULL OR agent = ?) ORDER BY started_at DESC LIMIT ?", (agent, agent, limit)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["pass_rate"] = _rate(d)
        out.append(d)
    return out


def get_run(run_id: str) -> dict | None:
    with get_db() as conn:
        run = conn.execute("SELECT * FROM eval_runs WHERE id = ?", (run_id,)).fetchone()
        if not run:
            return None
        results = conn.execute("SELECT * FROM eval_results WHERE run_id = ? ORDER BY created_at, case_id", (run_id,)).fetchall()
    out = dict(run)
    out["pass_rate"] = _rate(out)
    out["results"] = [{**dict(r), "failures": json.loads(r["failures"] or "[]")} for r in results]
    out["comparison"] = compare(out)
    return out


def compare(run: dict) -> dict | None:
    """This run against the finished run just before it for the same agent: what broke, what was fixed, what changed underneath."""
    with get_db() as conn:
        prev = conn.execute(
            "SELECT * FROM eval_runs WHERE agent=? AND id<>? AND status IN ('done','stopped') AND started_at < ? ORDER BY started_at DESC LIMIT 1",
            (run["agent"], run["id"], run["started_at"])).fetchone()
        if not prev:
            return None
        now_rows = {r["case_id"]: r["status"] for r in conn.execute("SELECT case_id, status FROM eval_results WHERE run_id=?", (run["id"],))}
        was_rows = {r["case_id"]: r["status"] for r in conn.execute("SELECT case_id, status FROM eval_results WHERE run_id=?", (prev["id"],))}
    prev = dict(prev)
    return {
        "previous_run": prev["id"], "previous_at": prev["started_at"], "previous_pass_rate": _rate(prev),
        "regressed": sorted(c for c, s in now_rows.items() if s == "fail" and was_rows.get(c) == "pass"),
        "fixed": sorted(c for c, s in now_rows.items() if s == "pass" and was_rows.get(c) == "fail"),
        "new": sorted(c for c in now_rows if c not in was_rows),
        "agent_changed": bool(prev["agent_hash"]) and prev["agent_hash"] != run.get("agent_hash"),
        "model_changed": prev["model"] != run.get("model"),
        "cost_change_usd": round((run.get("cost_usd") or 0) - (prev["cost_usd"] or 0), 4),
    }


def agent_overview() -> list[dict]:
    """Every agent that has cases: how many, and how its latest finished run went."""
    out = []
    for name in agents_with_cases():
        try:
            n = len(load_cases(name))
            err = ""
        except Exception as exc:
            n, err = 0, str(exc)[:200]
        last = next(iter(list_runs(name, 1)), None)
        out.append({"agent": name, "cases": n, "problem": err,
                    "last_run": ({k: last[k] for k in ("id", "status", "started_at", "pass_rate", "passed", "failed", "errors")} if last else None)})
    return out
