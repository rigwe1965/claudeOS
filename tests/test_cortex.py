"""Cortex phase 1: it notices, ranks and recommends. It is off by default and has no way to act (cortex/, /api/v1/cortex)."""
import re
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from core.auth import create_user
from core.database import get_db
from cortex import brain, senses

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def cx(fresh_db, monkeypatch):
    for name in ("CORTEX_ENABLED", "CORTEX_LLM", "CORTEX_MAX_NEW_PER_CYCLE", "CORTEX_MAX_LLM_CALLS_PER_DAY", "CORTEX_RESURFACE_H"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _ns(slug):
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO namespaces (id, slug, display_name) VALUES (?, ?, ?)", (slug, slug, slug))


def _ticket(tid, ns="acme", title="Printer broken", priority=2, status="open", due="2000-01-01 00:00:00", updated="2026-12-01 00:00:00"):
    _ns(ns)
    with get_db() as conn:
        conn.execute("INSERT INTO tickets (id, namespace, created_by, title, description, status, priority, sla_due_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     (tid, ns, "u", title, "d", status, priority, due, updated))


def _insights(**kw):
    return brain.list_insights(**kw)


# ---- off by default, no side effects ------------------------------------------------------------------------------

def test_off_by_default_writes_nothing(cx):
    _ticket("t1")
    out = brain.run_cycle()
    assert out["ran"] is False and "off" in out["reason"]
    assert _insights() == []
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM cortex_cycles").fetchone()["n"] == 0


def test_dry_run_shows_what_it_would_say_but_writes_and_calls_nothing(cx):
    cx.setenv("CORTEX_LLM", "true")
    _ticket("t1")
    with patch("cortex.brain._explain") as model:
        out = brain.run_cycle(dry_run=True)
    assert out["ran"] and out["created"] == 0 and len(out["insights"]) == 1
    assert out["insights"][0]["kind"] == "ticket_overdue" and out["insights"][0]["next_step"]
    model.assert_not_called()
    assert _insights() == []


def test_the_scheduler_registers_nothing_while_off_and_one_job_when_on(cx):
    from workflows import scheduler
    sched = MagicMock()
    scheduler._register_cortex_job(sched)
    sched.add_job.assert_not_called()
    cx.setenv("CORTEX_ENABLED", "true")
    scheduler._register_cortex_job(sched)
    assert sched.add_job.call_count == 1 and sched.add_job.call_args.kwargs["id"] == "claudeos_cortex"


# ---- behaviour ----------------------------------------------------------------------------------------------------

def test_overdue_ticket_becomes_one_insight_and_is_not_repeated(cx):
    cx.setenv("CORTEX_ENABLED", "true")
    _ticket("t1", priority=1)
    assert brain.run_cycle()["created"] == 1
    assert brain.run_cycle()["created"] == 0
    rows = _insights()
    assert len(rows) == 1 and rows[0]["severity"] == "high" and rows[0]["namespace"] == "acme" and rows[0]["source"] == "rules"


def test_an_insight_resolves_itself_when_the_cause_is_gone(cx):
    cx.setenv("CORTEX_ENABLED", "true")
    _ticket("t1")
    brain.run_cycle()
    with get_db() as conn:
        conn.execute("UPDATE tickets SET status='closed' WHERE id='t1'")
    out = brain.run_cycle()
    assert out["resolved"] == 1 and _insights()[0]["status"] == "resolved"


def test_dismissed_stays_quiet_then_returns_after_the_window(cx):
    cx.setenv("CORTEX_ENABLED", "true")
    _ticket("t1")
    brain.run_cycle()
    iid = _insights()[0]["id"]
    assert brain.decide(iid, "dismissed", "boss")["status"] == "dismissed"
    assert brain.run_cycle()["created"] == 0
    with get_db() as conn:
        conn.execute("UPDATE cortex_insights SET updated_at='2000-01-01T00:00:00Z' WHERE id=?", (iid,))
    assert brain.run_cycle()["created"] == 1


def test_stale_ticket_is_flagged_but_not_twice_as_overdue(cx):
    cx.setenv("CORTEX_ENABLED", "true")
    _ticket("old", due=None, updated="2000-01-01 00:00:00", title="Quiet one")
    _ticket("late", due="2000-01-01 00:00:00", updated="2000-01-01 00:00:00", title="Late one")
    kinds = sorted(i["kind"] for i in brain.run_cycle()["insights"])
    assert kinds == ["ticket_overdue", "ticket_stale"]


def test_new_insights_per_cycle_are_capped_and_worst_first(cx):
    cx.setenv("CORTEX_ENABLED", "true")
    cx.setenv("CORTEX_MAX_NEW_PER_CYCLE", "2")
    _ticket("low", priority=4, title="minor")
    _ticket("a", priority=1, title="a")
    _ticket("b", priority=1, title="b")
    out = brain.run_cycle()
    assert out["created"] == 2 and {i["severity"] for i in out["insights"]} == {"high"}


def test_a_failed_sense_never_resolves_anything(cx):
    cx.setenv("CORTEX_ENABLED", "true")
    _ticket("t1")
    brain.run_cycle()
    with get_db() as conn:
        conn.execute("UPDATE tickets SET status='closed' WHERE id='t1'")
    real = senses.SENSES

    def boom(conn):
        raise RuntimeError("db hiccup")
    with patch.object(senses, "SENSES", real + (boom,)):
        out = brain.run_cycle()
    assert out["resolved"] == 0 and _insights()[0]["status"] == "new"


def test_failing_workflow_and_expiring_approval_are_noticed(cx):
    cx.setenv("CORTEX_ENABLED", "true")
    _ns("acme")
    with get_db() as conn:
        conn.execute("INSERT INTO workflows (id, name, display_name, namespace) VALUES ('w1','nightly','Nightly','acme')")
        for i in range(2):
            conn.execute("INSERT INTO workflow_runs (id, workflow_id, status) VALUES (?, 'w1', 'failed')", (f"r{i}",))
        conn.execute("INSERT INTO action_approvals (id, namespace, tool_name, server, tool, tool_input, input_hash, expires_at) "
                     "VALUES ('a1','acme','mcp_x_y','x','y','{}','h', strftime('%Y-%m-%dT%H:%M:%SZ','now','+1 hours'))")
    kinds = {i["kind"] for i in brain.run_cycle()["insights"]}
    assert kinds == {"workflow_failing", "approval_expiring"}


# ---- the model: optional, budgeted, isolated ----------------------------------------------------------------------

def test_model_text_is_added_when_on_and_one_call_is_made_per_client(cx):
    cx.setenv("CORTEX_ENABLED", "true")
    cx.setenv("CORTEX_LLM", "true")
    _ticket("t1", ns="acme")
    _ticket("t2", ns="beta")
    seen = []

    def fake(ns, items):
        seen.append((ns, {s["namespace"] for s in items}))
        return {brain.fingerprint(s): (f"why {ns}", f"do {ns}") for s in items}, 10, 5

    with patch("cortex.brain._explain", side_effect=fake):
        out = brain.run_cycle()
    assert sorted(seen) == [("acme", {"acme"}), ("beta", {"beta"})]            # one client per call, never mixed
    assert out["llm_calls"] == 2 and out["tokens_in"] == 20
    assert {i["source"] for i in _insights()} == {"llm"}


def test_daily_model_budget_is_a_hard_cap(cx):
    cx.setenv("CORTEX_ENABLED", "true")
    cx.setenv("CORTEX_LLM", "true")
    cx.setenv("CORTEX_MAX_LLM_CALLS_PER_DAY", "1")
    _ticket("t1", ns="acme")
    _ticket("t2", ns="beta")
    with patch("cortex.brain._explain", return_value=({}, 1, 1)) as model:
        brain.run_cycle()
        assert model.call_count == 1
        _ticket("t3", ns="gamma")
        brain.run_cycle()
        assert model.call_count == 1                                          # budget used up: rule text only
    assert len(_insights()) == 3


def test_a_model_failure_or_junk_keeps_the_rule_text(cx):
    cx.setenv("CORTEX_ENABLED", "true")
    cx.setenv("CORTEX_LLM", "true")
    _ticket("t1")
    client = MagicMock()
    client.messages.create.return_value = MagicMock(content=[MagicMock(type="text", text="not json at all")], usage=None)
    with patch("agents.executor._get_client", return_value=client):
        out = brain.run_cycle()
    assert out["created"] == 1
    row = _insights()[0]
    assert row["source"] == "rules" and row["next_step"] == brain.NEXT_STEP["ticket_overdue"]

    _ticket("t2", title="x")
    client.messages.create.side_effect = RuntimeError("api down")
    with patch("agents.executor._get_client", return_value=client):
        assert brain.run_cycle()["created"] == 1


def test_model_answers_for_unknown_fingerprints_and_long_text_are_handled(cx):
    cx.setenv("CORTEX_ENABLED", "true")
    cx.setenv("CORTEX_LLM", "true")
    _ticket("t1")
    fp = "ticket_overdue:t1"
    reply = ('[{"fingerprint": "%s", "why": "%s", "next_step": "call them"}, {"fingerprint": "ticket_overdue:other", "why": "x", "next_step": "y"}]'
             % (fp, "w" * 5000))
    client = MagicMock()
    client.messages.create.return_value = MagicMock(content=[MagicMock(type="text", text="```json\n" + reply + "\n```")],
                                                    usage=MagicMock(input_tokens=7, output_tokens=3))
    with patch("agents.executor._get_client", return_value=client):
        out = brain.run_cycle()
    row = _insights()[0]
    assert row["source"] == "llm" and len(row["why"]) == brain.TEXT_CAP and row["next_step"] == "call them"
    assert out["tokens_in"] == 7
    system = client.messages.create.call_args.kwargs["system"]
    assert "DATA" in system and "cannot act" in system


# ---- it has no way to act -----------------------------------------------------------------------------------------

def test_senses_only_ever_read():
    text = (ROOT / "cortex" / "senses.py").read_text(encoding="utf-8")
    statements = re.findall(r'execute\(\s*"([A-Za-z]+)', text)
    assert statements and set(statements) == {"SELECT"}


def test_cortex_never_touches_connectors_mail_approvals_or_agent_runs():
    for path in (ROOT / "cortex").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        for forbidden in ("connectors", "notifications", "approvals.decide", "approvals.request", "run_approved", "execute(", "dispatcher",
                          "trigger_now", "smtplib"):
            if path.name == "digest.py" and forbidden == "notifications":
                continue        # the daily digest (phase 2) is the one place allowed to use the existing mailer; see test_cortex_phase2.py
            if path.name == "proposals.py" and forbidden == "approvals.request":
                continue        # phase 4: the one place allowed to QUEUE a proposal (never decide or run one); see test_cortex_phase4.py
            code = [ln for ln in text.splitlines() if forbidden in ln and not ln.lstrip().startswith(("#", '"', "*", "-"))]
            assert not [ln for ln in code if "conn.execute" not in ln and "def " not in ln], f"{path.name}: {forbidden}"


# ---- API ----------------------------------------------------------------------------------------------------------

def _login(client, username, role, namespace=None):
    if namespace:
        _ns(namespace)
    create_user(username, "Passw0rd!x1", role=role, namespace=namespace)
    r = client.post("/api/v1/auth/login", json={"username": username, "password": "Passw0rd!x1"})
    assert r.status_code == 200, r.json
    return {"Authorization": f"Bearer {r.json['access_token']}"}


def test_api_is_for_admin_and_operator_only(client, cx):
    for role, ns in (("client", "acme"), ("viewer", "acme"), ("staff", None)):
        h = _login(client, f"u-{role}", role, ns)
        assert client.get("/api/v1/cortex/status", headers=h).status_code == 403
        assert client.get("/api/v1/cortex/insights", headers=h).status_code == 403
        assert client.post("/api/v1/cortex/run", headers=h, json={}).status_code == 403
    assert client.get("/api/v1/cortex/status").status_code == 401


def test_api_run_defaults_to_dry_run_and_real_run_needs_the_flag(client, auth_headers, cx):
    _ticket("t1")
    dry = client.post("/api/v1/cortex/run", headers=auth_headers, json={})
    assert dry.status_code == 200 and dry.json["dry_run"] is True and dry.json["created"] == 0
    assert client.get("/api/v1/cortex/insights", headers=auth_headers).json["insights"] == []
    assert client.post("/api/v1/cortex/run", headers=auth_headers, json={"dry_run": False}).status_code == 409
    cx.setenv("CORTEX_ENABLED", "true")
    live = client.post("/api/v1/cortex/run", headers=auth_headers, json={"dry_run": False})
    assert live.status_code == 200 and live.json["created"] == 1


def test_api_acknowledge_dismiss_and_bad_ids(client, auth_headers, cx):
    cx.setenv("CORTEX_ENABLED", "true")
    _ticket("t1")
    brain.run_cycle()
    iid = client.get("/api/v1/cortex/insights?status=new", headers=auth_headers).json["insights"][0]["id"]
    assert client.post("/api/v1/cortex/insights/not-an-id/dismiss", headers=auth_headers).status_code == 400
    assert client.post("/api/v1/cortex/insights/" + "0" * 8 + "-0000-0000-0000-" + "0" * 12 + "/dismiss", headers=auth_headers).status_code == 404
    assert client.post(f"/api/v1/cortex/insights/{iid}/acknowledge", headers=auth_headers).json["status"] == "acknowledged"
    assert client.post(f"/api/v1/cortex/insights/{iid}/dismiss", headers=auth_headers).json["status"] == "dismissed"
    assert client.post(f"/api/v1/cortex/insights/{iid}/dismiss", headers=auth_headers).status_code == 404       # already closed
    assert client.get("/api/v1/cortex/insights?status=bogus", headers=auth_headers).status_code == 400
    st = client.get("/api/v1/cortex/status", headers=auth_headers).json
    assert st["enabled"] is True and st["insights"] == {"dismissed": 1} and st["last_cycle"]["signals"] == 1
