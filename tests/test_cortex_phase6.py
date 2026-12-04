"""Cortex phase 6: the activity notice (CORTEX_NOTIFY) and the Cortex health panel (cortex/health.py, GET /api/v1/cortex/health).

The notice is off by default, sent once per cycle that queued a request or acted alone, carries counts only (never client text), never
raises and never costs a proposal. The health view is read-only and shows counts, times and client names only."""
from pathlib import Path

import pytest

from core.auth import create_user
from core.database import get_db
from cortex import brain, digest, health

ROOT = Path(__file__).resolve().parent.parent
SECRET = "client-secret-ssn-123-45-6789"


@pytest.fixture()
def cx(fresh_db, monkeypatch):
    for name in ("CORTEX_ENABLED", "CORTEX_PROPOSE", "CORTEX_AUTONOMY", "CORTEX_NOTIFY", "CORTEX_DIGEST", "CORTEX_DIGEST_EMAIL", "NOTIFY_EMAIL",
                 "CORTEX_LLM", "APPROVALS_NOTIFY", "CORTEX_INTERVAL_MIN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CORTEX_ENABLED", "true")

    class Sent(list):
        ok = True
    sent = Sent()
    monkeypatch.setattr("core.notifications.send_email", lambda to, subject, body: (sent.append((to, subject, body)), sent.ok)[1])
    return monkeypatch, sent


def _notify_on(mp, to="owner@example.com"):
    mp.setenv("CORTEX_PROPOSE", "true")
    mp.setenv("CORTEX_NOTIFY", "true")
    mp.setenv("CORTEX_DIGEST_EMAIL", to)


def _ns(slug):
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO namespaces (id, slug, display_name) VALUES (?, ?, ?)", (slug, slug, slug))


def _workflow(name, ns="acme", failed=3):
    _ns(ns)
    with get_db() as conn:
        conn.execute("INSERT INTO workflows (id, name, display_name, trigger_type, namespace, enabled) VALUES (?,?,?,?,?,1)",
                     (f"id-{name}", name, name, "manual", ns))
        for n in range(failed):
            conn.execute("INSERT INTO workflow_runs (id, workflow_id, status, started_at) VALUES (?,?,?,datetime('now'))",
                         (f"{name}-r{n}", f"id-{name}", "failed"))


def _decision(ns, status, n=1, server="@cortex", days_ago=1):
    _ns(ns)
    with get_db() as conn:
        for _ in range(n):
            k = conn.execute("SELECT COUNT(*) AS c FROM action_approvals").fetchone()["c"]
            conn.execute("INSERT INTO action_approvals (id, namespace, tool_name, server, tool, tool_input, input_hash, expires_at, status, decided_by, decided_at, requested_at) "
                         "VALUES (?,?,?,?,?,?,?, strftime('%Y-%m-%dT%H:%M:%SZ','now','+1 hours'), ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ','now', ?), strftime('%Y-%m-%dT%H:%M:%SZ','now', ?))",
                         (f"s-{ns}-{status}-{server}-{k}", ns, "t", server, "pause_workflow", "{}", f"h{k}", status, "ann", f"-{days_ago} days", f"-{days_ago} days"))


def _cycle(minutes_ago, note=""):
    with get_db() as conn:
        conn.execute("INSERT INTO cortex_cycles (id, started_at, signals, created, note) VALUES (?, strftime('%Y-%m-%dT%H:%M:%SZ','now', ?), 2, 1, ?)",
                     (f"c{minutes_ago}{note}", f"-{minutes_ago} minutes", note))


# ---- the activity notice -----------------------------------------------------------------------------------------------

def test_notice_is_off_by_default_and_needs_cortex_on(cx):
    mp, sent = cx
    mp.setenv("CORTEX_PROPOSE", "true")
    mp.setenv("CORTEX_DIGEST_EMAIL", "owner@example.com")
    _workflow("sync")
    brain.run_cycle()
    assert sent == [] and digest.notice_enabled() is False
    mp.setenv("CORTEX_NOTIFY", "true")
    mp.delenv("CORTEX_ENABLED")
    assert digest.notice_enabled() is False and digest.send_activity_notice(1, 1) is False and sent == []


def test_one_mail_per_cycle_with_counts_only(cx):
    mp, sent = cx
    _notify_on(mp)
    _workflow(f"wf-{SECRET}")
    _workflow("other", ns="beta")
    out = brain.run_cycle()
    assert out["proposed"] == 2
    [(to, subject, body)] = sent
    assert to == "owner@example.com" and "needs you" in subject
    assert "2 requests waiting" in body
    assert SECRET not in body and SECRET not in subject and "acme" not in body
    brain.run_cycle()                                               # nothing new: no second mail
    assert len(sent) == 1


def test_no_mail_for_a_dry_run_or_a_quiet_cycle(cx):
    mp, sent = cx
    _notify_on(mp)
    _workflow("sync")
    brain.run_cycle(dry_run=True)
    assert sent == []
    with get_db() as conn:
        conn.execute("DELETE FROM workflow_runs")
    assert brain.run_cycle()["proposed"] == 0 and sent == []


def test_acting_alone_is_announced_with_the_undo_hint(cx):
    mp, sent = cx
    _notify_on(mp)
    assert digest.send_activity_notice(2, 0) is True
    [(_, subject, body)] = sent
    assert "acted on its own" in subject and "2 actions taken by Cortex" in body and "undone" in body and "waiting" not in body


def test_no_recipient_or_a_mail_failure_never_costs_a_proposal(cx):
    mp, sent = cx
    _notify_on(mp)
    mp.delenv("CORTEX_DIGEST_EMAIL")
    _workflow("sync")
    assert brain.run_cycle()["proposed"] == 1 and sent == []         # no recipient: nothing sent, nothing raised
    mp.setenv("CORTEX_DIGEST_EMAIL", "owner@example.com")
    sent.ok = False
    _workflow("sync2")
    assert brain.run_cycle()["proposed"] == 1                        # the mailer refuses: the proposal still exists
    mp.setattr("core.notifications.send_email", lambda *a: (_ for _ in ()).throw(RuntimeError("smtp down")))
    _workflow("sync3")
    assert brain.run_cycle()["proposed"] == 1
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM action_approvals WHERE server='@cortex'").fetchone()["n"] == 3


def test_status_reports_the_switch(cx):
    mp, _ = cx
    assert brain.status()["notify"] is False
    mp.setenv("CORTEX_NOTIFY", "true")
    assert brain.status()["notify"] is True


# ---- the health view ---------------------------------------------------------------------------------------------------

def test_health_states(cx):
    mp, _ = cx
    mp.delenv("CORTEX_ENABLED")
    assert health.snapshot()["state"] == "off"
    mp.setenv("CORTEX_ENABLED", "true")
    assert health.snapshot()["state"] == "waiting"
    _cycle(5)
    assert health.snapshot()["state"] == "ok"
    with get_db() as conn:
        conn.execute("DELETE FROM cortex_cycles")
    _cycle(200)                                                      # interval 30 min: 200 min of silence is stalled
    assert health.snapshot()["state"] == "stalled"
    with get_db() as conn:
        conn.execute("DELETE FROM cortex_cycles")
    _cycle(5, note="a sense failed")
    assert health.snapshot()["state"] == "degraded"


def test_health_counts_only_cortex_proposals_in_the_window(cx):
    _decision("acme", "executed", n=3)
    _decision("acme", "denied", n=1)
    _decision("acme", "pending", n=2)
    _decision("acme", "expired", n=1)
    _decision("acme", "executed", n=4, server="some-connector")      # an ordinary connector approval is not Cortex's
    _decision("acme", "executed", n=5, days_ago=60)                  # outside the window
    p = health.snapshot()["proposals"]
    assert (p["approved"], p["denied"], p["waiting"], p["expired"], p["decided"]) == (3, 1, 2, 1, 4)


def test_health_shows_progress_toward_autonomy_and_autonomous_actions(cx):
    _decision("acme", "executed", n=2)
    with get_db() as conn:
        conn.execute("INSERT INTO cortex_autonomy_log (id, namespace, action, target, insight_id) VALUES ('a1','acme','pause_workflow','sync','i1')")
        conn.execute("INSERT INTO cortex_autonomy_log (id, namespace, action, target, insight_id, undone_at, undone_by) "
                     "VALUES ('a2','acme','pause_workflow','sync2','i2','2026-12-04T10:00:00Z','ann')")
    h = health.snapshot()
    [c] = h["clients"]
    assert (c["namespace"], c["approved"], c["earned"]) == ("acme", 2, False) and h["needed"] == 5
    assert h["autonomous"] == {"acted": 2, "undone": 1}


def test_health_carries_no_free_text_and_changes_nothing(cx):
    _workflow(f"wf-{SECRET}")
    brain.run_cycle()
    with get_db() as conn:
        before = [conn.execute(f"SELECT COUNT(*) AS n FROM {t}").fetchone()["n"] for t in ("cortex_insights", "action_approvals", "workflows", "cortex_cycles")]
    out = health.snapshot()
    with get_db() as conn:
        after = [conn.execute(f"SELECT COUNT(*) AS n FROM {t}").fetchone()["n"] for t in ("cortex_insights", "action_approvals", "workflows", "cortex_cycles")]
    assert before == after and SECRET not in repr(out)


def test_health_api_is_for_admin_and_operator_only(client, auth_headers, cx):
    assert client.get("/api/v1/cortex/health").status_code == 401
    r = client.get("/api/v1/cortex/health", headers=auth_headers)
    assert r.status_code == 200 and r.json["state"] in ("ok", "waiting", "off", "stalled", "degraded") and "switches" in r.json
    _ns("acme")
    for role, ns in (("client", "acme"), ("viewer", "acme"), ("staff", None)):
        create_user(f"u-{role}", "Passw0rd!x1", role=role, namespace=ns)
        tok = client.post("/api/v1/auth/login", json={"username": f"u-{role}", "password": "Passw0rd!x1"}).json["access_token"]
        assert client.get("/api/v1/cortex/health", headers={"Authorization": f"Bearer {tok}"}).status_code == 403


def test_health_module_only_reads(cx):
    code = (ROOT / "cortex" / "health.py").read_text(encoding="utf-8")
    for word in ("INSERT", "UPDATE", "DELETE", "approvals.request", "approvals.decide", "send_email", "get_db"):
        if word == "get_db":
            continue
        assert word not in code, word


# ---- the Insights page section -----------------------------------------------------------------------------------------

def _health_page():
    import streamlit as st
    from dashboard._pages import _insights

    H = st.session_state.get("_h")
    _insights._health(lambda path, timeout=3: H)


def _run(h):
    pytest.importorskip("streamlit.testing.v1")
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_function(_health_page, default_timeout=20)
    at.session_state["_h"] = h
    return at.run()


GOOD = {"state": "ok", "message": "Cortex is looking on schedule.", "window_days": 30, "switches": {"enabled": True, "notify": False},
        "last_cycle": {"minutes_ago": 4, "interval_min": 30, "signals": 2, "created": 1}, "insights": {"new": 2},
        "proposals": {"waiting": 1, "approved": 3, "denied": 0, "expired": 0, "decided": 3}, "autonomous": {"acted": 0, "undone": 0},
        "clients": [{"namespace": "<b>acme</b>", "approved": 3, "denied": 0, "earned": False}], "needed": 5}


def test_page_shows_state_and_progress_as_plain_text():
    at = _run(GOOD)
    assert not at.exception
    assert any(t.value.startswith("OK:") for t in at.text) and any("3 approved" in t.value for t in at.text)
    assert len(at.get("progress")) == 1


def test_page_survives_a_failed_or_odd_answer():
    assert not _run(None).exception
    assert not _run({"nonsense": 1}).exception
    assert not _run({**GOOD, "clients": None, "last_cycle": None, "proposals": None, "autonomous": None, "switches": None}).exception


def test_nothing_to_say_means_no_mail(cx):
    mp, sent = cx
    _notify_on(mp)
    assert digest.send_activity_notice(0, 0) is False and sent == []
