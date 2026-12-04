"""Cortex phase 5: bounded autonomy. Cortex may pause a repeatedly failing workflow ALONE, but only where all of these hold:
switched on, client opted in by an admin, earned from recorded approvals, under the daily budget, never overruled by a person.
Anything that does not qualify is still proposed for a person (phase 4). Every autonomous action is logged and undoable."""
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from core import approvals
from core.auth import create_user
from core.database import get_db
from cortex import autonomy, brain, proposals

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def cx(fresh_db, monkeypatch):
    for name in ("CORTEX_ENABLED", "CORTEX_PROPOSE", "CORTEX_AUTONOMY", "CORTEX_MAX_AUTO_PER_DAY", "CORTEX_MAX_PROPOSALS_PER_CYCLE",
                 "CORTEX_LLM", "APPROVALS_NOTIFY", "APPROVALS_MAX_PENDING"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CORTEX_ENABLED", "true")
    return monkeypatch


def _all_on(mp):
    mp.setenv("CORTEX_PROPOSE", "true")
    mp.setenv("CORTEX_AUTONOMY", "true")


def _ns(slug):
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO namespaces (id, slug, display_name) VALUES (?, ?, ?)", (slug, slug, slug))


def _workflow(name, ns="acme", failed=3, enabled=1, trigger="manual"):
    _ns(ns)
    with get_db() as conn:
        conn.execute("INSERT INTO workflows (id, name, display_name, trigger_type, namespace, enabled) VALUES (?,?,?,?,?,?)",
                     (f"id-{name}", name, name, trigger, ns, enabled))
        for n in range(failed):
            conn.execute("INSERT INTO workflow_runs (id, workflow_id, status, started_at) VALUES (?,?,?,datetime('now'))",
                         (f"{name}-r{n}", f"id-{name}", "failed"))


def _enabled(name):
    with get_db() as conn:
        return bool(conn.execute("SELECT enabled FROM workflows WHERE name = ?", (name,)).fetchone()["enabled"])


def _decision(ns, status, n=1, days_ago=1, server="@cortex", tool="pause_workflow", by="ann"):
    """Seed past decisions in the approval queue (what a person actually did)."""
    _ns(ns)
    with get_db() as conn:
        for _ in range(n):
            k = conn.execute("SELECT COUNT(*) AS c FROM action_approvals").fetchone()["c"]
            conn.execute("INSERT INTO action_approvals (id, namespace, tool_name, server, tool, tool_input, input_hash, expires_at, status, decided_by, decided_at) "
                         "VALUES (?,?,?,?,?,?,?, strftime('%Y-%m-%dT%H:%M:%SZ','now','+1 hours'), ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ','now', ?))",
                         (f"seed-{ns}-{status}-{k}", ns, "cortex_pause_workflow", server, tool, "{}", f"h{k}", status, by, f"-{days_ago} days"))


def _earn(ns="acme", approved=5):
    _decision(ns, "executed", approved)


def _optin(ns="acme"):
    _ns(ns)
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO cortex_autonomy_optin(namespace, action, enabled_by) VALUES (?, 'pause_workflow', 'admin')", (ns,))


def _pending():
    return approvals.list_approvals(status="pending")


def _ready(cx, ns="acme"):
    _all_on(cx)
    _earn(ns)
    _optin(ns)


# ---- off by default, and every condition matters --------------------------------------------------------------------

def test_off_by_default_and_needs_all_three_switches(cx):
    assert autonomy.enabled() is False
    cx.setenv("CORTEX_PROPOSE", "true")
    assert autonomy.enabled() is False                                    # proposals alone is not autonomy
    cx.setenv("CORTEX_AUTONOMY", "true")
    assert autonomy.enabled() is True
    cx.delenv("CORTEX_ENABLED")
    assert autonomy.enabled() is False


def test_switch_off_means_proposal_only_even_when_earned_and_opted_in(cx):
    _ready(cx)
    cx.setenv("CORTEX_AUTONOMY", "false")
    _workflow("sync")
    out = brain.run_cycle()
    assert (out["acted"], out["proposed"]) == (0, 1) and _enabled("sync") is True and len(_pending()) == 1


def test_earned_and_opted_in_pauses_alone_and_logs_it(cx):
    _ready(cx)
    _workflow("sync", trigger="schedule")
    with patch("workflows.scheduler.unschedule_workflow") as unsched:
        out = brain.run_cycle()
    assert (out["acted"], out["proposed"]) == (1, 0)
    assert _enabled("sync") is False and unsched.called
    assert _pending() == []                                               # nothing waits: it already happened
    [a] = autonomy.actions()
    assert (a["namespace"], a["action"], a["target"], a["undone_at"]) == ("acme", "pause_workflow", "sync", "")
    [i] = brain.list_insights()
    assert a["insight_id"] == i["id"]
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM auth_events WHERE event_type = 'cortex_auto_action'").fetchone()["n"] == 1


def test_not_opted_in_is_proposed_instead(cx):
    _all_on(cx)
    _earn()
    _workflow("sync")
    out = brain.run_cycle()
    assert (out["acted"], out["proposed"]) == (0, 1) and _enabled("sync") is True


def test_not_earned_is_proposed_instead(cx):
    _all_on(cx)
    _optin()
    _decision("acme", "executed", 4)                                      # one short of the minimum
    _workflow("sync")
    out = brain.run_cycle()
    assert (out["acted"], out["proposed"]) == (0, 1) and _enabled("sync") is True


# ---- what counts as evidence ----------------------------------------------------------------------------------------

def test_evidence_rules(cx):
    _ns("acme")
    assert autonomy.evidence("acme")["earned"] is False
    _decision("acme", "executed", 5)
    assert autonomy.evidence("acme")["earned"] is True
    _decision("acme", "denied", 1, days_ago=60)                           # an old no: 5 of 6 is 83%, under 90%
    assert autonomy.evidence("acme")["earned"] is False
    _decision("acme", "executed", 5)                                      # 10 of 11 = 91%: earned again
    assert autonomy.evidence("acme")["earned"] is True
    _decision("acme", "denied", 1, days_ago=2)                            # a recent no always blocks
    ev = autonomy.evidence("acme")
    assert ev["recent_denied"] == 1 and ev["earned"] is False


def test_evidence_ignores_old_failed_expired_other_clients_and_connectors(cx):
    _decision("acme", "executed", 5, days_ago=200)                        # outside the 90-day window
    _decision("acme", "failed", 5)
    _decision("acme", "expired", 5)
    _decision("acme", "executed", 5, server="github")                     # a connector approval, not Cortex's
    _decision("acme", "executed", 5, tool="other_tool")
    _decision("other", "executed", 9)
    assert autonomy.evidence("acme")["approved"] == 0
    assert autonomy.evidence("other")["approved"] == 9 and autonomy.evidence("other")["earned"] is True


def test_one_clients_record_never_covers_another(cx):
    _all_on(cx)
    _earn("acme")
    _optin("acme")
    _workflow("beta-sync", ns="beta")
    out = brain.run_cycle()
    assert (out["acted"], out["proposed"]) == (0, 1) and _enabled("beta-sync") is True


# ---- budget, override, undo -----------------------------------------------------------------------------------------

def test_daily_budget_then_the_rest_is_proposed(cx):
    _ready(cx)
    _workflow("a-sync")
    _workflow("b-sync")
    out = brain.run_cycle()
    assert (out["acted"], out["proposed"]) == (1, 1)                      # default 1 per client per day
    paused = [n for n in ("a-sync", "b-sync") if not _enabled(n)]
    assert len(paused) == 1


def test_undo_switches_it_back_on_and_cortex_never_repeats_it(cx):
    _ready(cx)
    cx.setenv("CORTEX_MAX_AUTO_PER_DAY", "10")
    _workflow("sync", trigger="schedule")
    with patch("workflows.scheduler.unschedule_workflow"):
        brain.run_cycle()
    [a] = autonomy.actions()
    with patch("workflows.scheduler.schedule_workflow") as sched:
        done = autonomy.undo(a["id"], "ann")
    assert done and _enabled("sync") is True and sched.called
    assert autonomy.undo(a["id"], "ann") is None                          # once only
    [a] = autonomy.actions()
    assert a["undone_by"] == "ann" and a["undone_at"]
    with get_db() as conn:
        conn.execute("UPDATE cortex_insights SET status='resolved'")      # the same problem comes back later
        conn.execute("INSERT INTO workflow_runs (id, workflow_id, status, started_at) VALUES ('again','id-sync','failed',datetime('now'))")
    out = brain.run_cycle()
    assert out["acted"] == 0 and _enabled("sync") is True                 # a person overruled Cortex: it asks instead
    assert out["proposed"] == 1


def test_a_recent_denial_stops_autonomy(cx):
    _ready(cx)
    _decision("acme", "denied", 1, days_ago=1)
    _decision("acme", "executed", 20)
    _workflow("sync")
    out = brain.run_cycle()
    assert out["acted"] == 0 and _enabled("sync") is True


def test_dry_run_shows_what_it_would_do_and_changes_nothing(cx):
    _ready(cx)
    _workflow("sync")
    out = brain.run_cycle(dry_run=True)
    assert out["would_act"] == [{"namespace": "acme", "action": "pause_workflow", "workflow": "sync"}]
    assert (out["acted"], out["proposed"]) == (0, 0)
    assert _enabled("sync") is True and autonomy.actions() == [] and _pending() == []


def test_a_failure_while_acting_never_costs_the_insight(cx):
    _ready(cx)
    _workflow("sync")
    with patch("cortex.proposals.run_action", side_effect=RuntimeError("boom")):
        out = brain.run_cycle()
    assert out["created"] == 1 and out["acted"] == 0 and _enabled("sync") is True
    assert len(brain.list_insights()) == 1


# ---- opting in, API ---------------------------------------------------------------------------------------------------

def _login(client, username, role, namespace=None):
    if namespace:
        _ns(namespace)
    create_user(username, "Passw0rd!x1", role=role, namespace=namespace)
    r = client.post("/api/v1/auth/login", json={"username": username, "password": "Passw0rd!x1"})
    assert r.status_code == 200, r.json
    return {"Authorization": f"Bearer {r.json['access_token']}"}


def test_opt_in_is_refused_until_earned_then_allowed_for_admin_only(client, auth_headers, cx):
    _ns("acme")
    r = client.put("/api/v1/cortex/autonomy/acme", headers=auth_headers, json={"pause_workflow": True})
    assert r.status_code == 409 and "Not earned" in r.json["error"] and not autonomy.opted_in("acme", "pause_workflow")
    _earn()
    op = _login(client, "olga", "operator")
    assert client.put("/api/v1/cortex/autonomy/acme", headers=op, json={"pause_workflow": True}).status_code == 403
    assert client.put("/api/v1/cortex/autonomy/acme", headers=auth_headers, json={"pause_workflow": "yes"}).status_code == 400
    ok = client.put("/api/v1/cortex/autonomy/acme", headers=auth_headers, json={"pause_workflow": True})
    assert ok.status_code == 200 and autonomy.opted_in("acme", "pause_workflow")
    assert client.put("/api/v1/cortex/autonomy/nowhere", headers=auth_headers, json={"pause_workflow": True}).status_code == 409
    off = client.put("/api/v1/cortex/autonomy/acme", headers=auth_headers, json={"pause_workflow": False})
    assert off.status_code == 200 and not autonomy.opted_in("acme", "pause_workflow")


def test_overview_and_undo_through_the_api(client, auth_headers, cx):
    _ready(cx)
    _workflow("sync")
    assert client.post("/api/v1/cortex/run", headers=auth_headers, json={"dry_run": False}).json["acted"] == 1
    assert client.get("/api/v1/cortex/status", headers=auth_headers).json["autonomy"] is True
    ov = client.get("/api/v1/cortex/autonomy", headers=auth_headers).json
    assert ov["enabled"] and ov["clients"][0]["earned"] and ov["clients"][0]["opted_in"] and len(ov["actions"]) == 1
    op = _login(client, "olga", "operator")
    assert client.post("/api/v1/cortex/autonomy/not-an-id/undo", headers=op, json={}).status_code == 404
    done = client.post(f"/api/v1/cortex/autonomy/{ov['actions'][0]['id']}/undo", headers=op, json={})
    assert done.status_code == 200 and _enabled("sync") is True
    assert client.post(f"/api/v1/cortex/autonomy/{ov['actions'][0]['id']}/undo", headers=op, json={}).status_code == 404


def test_other_roles_see_nothing(client, cx):
    for role, ns in (("client", "acme"), ("viewer", "acme"), ("staff", None)):
        h = _login(client, f"u-{role}", role, ns)
        assert client.get("/api/v1/cortex/autonomy", headers=h).status_code == 403
        assert client.post(f"/api/v1/cortex/autonomy/{'0' * 8}-0000-0000-0000-{'0' * 12}/undo", headers=h, json={}).status_code == 403
    assert client.get("/api/v1/cortex/autonomy").status_code == 401


# ---- structure ---------------------------------------------------------------------------------------------------------

def test_autonomy_never_writes_to_the_approval_queue_or_decides_anything():
    text = (ROOT / "cortex" / "autonomy.py").read_text(encoding="utf-8")
    assert not re.search(r"(INSERT INTO|UPDATE|DELETE FROM)\s+action_approvals", text)

    code = [ln for ln in text.splitlines() if not ln.lstrip().startswith(("#", '"'))]
    assert not [ln for ln in code if "import" in ln and "approvals" in ln]


def test_only_one_action_and_it_is_the_phase_4_one():
    assert autonomy.ACTIONS == ("pause_workflow",) == proposals.ACTIONS
    assert autonomy.MIN_APPROVED >= 5 and autonomy.MIN_SHARE >= 0.9


def test_migration_is_additive_only():
    sql = (ROOT / "memory" / "db" / "migrations" / "034_cortex_autonomy.sql").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in sql.splitlines() if not ln.strip().startswith("--"))
    assert not re.search(r"\b(DROP|DELETE|UPDATE|ALTER)\b", code, re.I)
    assert set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+)", code)) == {"cortex_autonomy_optin", "cortex_autonomy_log"}


# ---- the Insights page section -------------------------------------------------------------------------------------------

def _autonomy_page():
    import streamlit as st
    from dashboard._pages import _insights

    if "_ov" not in st.session_state:
        st.session_state["_ov"] = {"enabled": True, "max_per_day": 1, "needed": 5, "min_share": 0.9,
          "clients": [{"namespace": "acme", "approved": 6, "denied": 0, "earned": True, "opted_in": False},
                      {"namespace": "beta", "approved": 1, "denied": 0, "earned": False, "opted_in": False}],
          "actions": [{"id": "a" * 36, "namespace": "acme", "target": "<b>sync</b>", "acted_at": "2026-12-04T10:00:00Z", "undone_at": "", "undone_by": ""}]}
    OV = st.session_state["_ov"]

    def api_get(path, timeout=3):
        return OV if path == "/cortex/autonomy" else None

    def api_post(path, data=None, timeout=5, method="POST"):
        st.session_state.setdefault("_calls", []).append((method, path, data))
        if method == "PUT":                                              # like the real API: the next load shows the change
            OV["clients"][0]["opted_in"] = data["pause_workflow"]
        elif path.endswith("/undo"):
            OV["actions"][0]["undone_at"], OV["actions"][0]["undone_by"] = "2026-12-04T11:00:00Z", "ann"
        return {"ok": True}

    _insights._autonomy(api_get, api_post, st.session_state["user_role"])


def _auto_run(role):
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_function(_autonomy_page, default_timeout=20)
    at.session_state["user_role"] = role
    return at.run()


def test_page_lists_actions_with_undo_and_only_earned_clients_can_be_switched_on():
    at = _auto_run("admin")
    assert not at.exception
    assert any("paused <b>sync</b>" in t.value for t in at.text)         # shown as text, never as HTML
    next(b for b in at.button if b.label.startswith("Undo")).click()
    at.run()
    assert ("POST", f"/cortex/autonomy/{'a' * 36}/undo", {}) in at.session_state["_calls"]
    boxes = {c.key: c for c in at.checkbox}
    assert boxes["auto_acme"].disabled is False and boxes["auto_beta"].disabled is True
    boxes["auto_acme"].check().run()
    assert ("PUT", "/cortex/autonomy/acme", {"pause_workflow": True}) in at.session_state["_calls"]


def test_operator_sees_the_section_but_cannot_switch_anything_on():
    at = _auto_run("operator")
    assert not at.exception and not list(at.checkbox)
    assert any("acme: 6 approved" in t.value for t in at.text)
