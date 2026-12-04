"""Cortex phase 2: the Insights page and the daily digest email (dashboard/_pages/_insights.py, cortex/digest.py).

The digest is off by default, carries only counts and fixed labels (never client text), marks an insight as mentioned only after
the mail server accepted it, and never sends when there is nothing to say. The mailer is replaced by a recorder."""
import pytest

from core.database import get_db
from cortex import brain, digest

pytest.importorskip("streamlit.testing.v1")
from streamlit.testing.v1 import AppTest  # noqa: E402

SECRET = "client-secret-ssn-123-45-6789"


@pytest.fixture()
def mail(fresh_db, monkeypatch):
    for name in ("CORTEX_ENABLED", "CORTEX_DIGEST", "CORTEX_DIGEST_HOUR", "CORTEX_DIGEST_MIN_SEVERITY", "CORTEX_DIGEST_EMAIL", "NOTIFY_EMAIL"):
        monkeypatch.delenv(name, raising=False)
    class Sent(list):
        result = {"ok": True}
    sent = Sent()
    result = sent.result
    monkeypatch.setattr("core.notifications.send_email", lambda to, subject, body: (sent.append((to, subject, body)), result["ok"])[1])
    return sent


def _on(monkeypatch, to="owner@example.com"):
    monkeypatch.setenv("CORTEX_ENABLED", "true")
    monkeypatch.setenv("CORTEX_DIGEST", "true")
    monkeypatch.setenv("CORTEX_DIGEST_EMAIL", to)


def _insight(iid, ns="acme", kind="ticket_overdue", severity="high", status="new", title=f"Ticket past its deadline: {SECRET}"):
    with get_db() as conn:
        conn.execute("INSERT INTO cortex_insights (id, namespace, kind, fingerprint, severity, title, detail, status) VALUES (?,?,?,?,?,?,?,?)",
                     (iid, ns, kind, f"{kind}:{iid}", severity, title, f"detail {SECRET}", status))


def _digested():
    with get_db() as conn:
        return {r["id"] for r in conn.execute("SELECT id FROM cortex_insights WHERE digested_at != ''").fetchall()}


# ---- digest -------------------------------------------------------------------------------------------------------

def test_off_by_default_and_needs_cortex_on_too(mail, monkeypatch):
    _insight("i1")
    assert digest.run_digest()["sent"] is False and mail == []
    monkeypatch.setenv("CORTEX_DIGEST", "true")             # digest alone is not enough
    assert digest.enabled() is False and digest.run_digest()["sent"] is False and mail == []
    monkeypatch.delenv("CORTEX_DIGEST")
    monkeypatch.setenv("CORTEX_ENABLED", "true")            # Cortex alone is not enough either
    assert digest.enabled() is False


def test_sends_counts_only_and_never_client_text(mail, monkeypatch):
    _on(monkeypatch)
    _insight("i1")
    _insight("i2", kind="workflow_failing")
    _insight("i3", ns="beta")
    out = digest.run_digest()
    assert out["sent"] and out["insights"] == 3
    (to, subject, body), = mail
    assert to == "owner@example.com" and "3 things" in subject
    for expected in ("acme", "beta", "1 ticket past its deadline", "1 workflow keeps failing", "Insights"):
        assert expected in body
    assert SECRET not in subject + body and "detail" not in body.lower().replace("details", "")
    assert _digested() == {"i1", "i2", "i3"}


def test_a_failed_send_marks_nothing_and_is_retried(mail, monkeypatch):
    _on(monkeypatch)
    _insight("i1")
    mail.result["ok"] = False
    assert digest.run_digest()["sent"] is False and _digested() == set()
    mail.result["ok"] = True
    assert digest.run_digest()["sent"] is True and _digested() == {"i1"}


def test_nothing_new_sends_nothing_and_nothing_is_mentioned_twice(mail, monkeypatch):
    _on(monkeypatch)
    assert digest.run_digest()["sent"] is False and mail == []
    _insight("i1")
    digest.run_digest()
    digest.run_digest()
    assert len(mail) == 1
    _insight("i2", kind="agent_errors")
    digest.run_digest()
    assert len(mail) == 2 and "1 agent failing often" in mail[1][2] and "ticket" not in mail[1][2].split("<ul>")[1].split("</ul>")[0]


def test_only_new_insights_at_or_above_the_severity_are_included(mail, monkeypatch):
    _on(monkeypatch)
    _insight("low", severity="low")
    _insight("med", severity="medium")
    _insight("seen", status="acknowledged")
    _insight("gone", status="resolved")
    _insight("no", status="dismissed")
    assert digest.run_digest()["sent"] is False and mail == []
    _insight("hi")
    digest.run_digest()
    assert _digested() == {"hi"}
    monkeypatch.setenv("CORTEX_DIGEST_MIN_SEVERITY", "medium")
    digest.run_digest()
    assert _digested() == {"hi", "med"}
    monkeypatch.setenv("CORTEX_DIGEST_MIN_SEVERITY", "nonsense")      # falls back to high
    assert digest.min_severity() == "high"


def test_no_recipient_sends_nothing_and_marks_nothing(mail, monkeypatch):
    monkeypatch.setenv("CORTEX_ENABLED", "true")
    monkeypatch.setenv("CORTEX_DIGEST", "true")
    _insight("i1")
    out = digest.run_digest()
    assert out["sent"] is False and "recipient" in out["reason"] and mail == [] and _digested() == set()
    monkeypatch.setenv("NOTIFY_EMAIL", "fallback@example.com")
    assert digest.run_digest()["sent"] and mail[0][0] == "fallback@example.com"


def test_dry_run_shows_the_text_but_sends_and_marks_nothing(mail, monkeypatch):
    _on(monkeypatch)
    _insight("i1")
    out = digest.run_digest(dry_run=True)
    assert out["sent"] is False and out["insights"] == 1 and "acme" in out["text"] and SECRET not in out["text"]
    assert mail == [] and _digested() == set()


def test_hostile_client_names_are_escaped_in_the_email(mail, monkeypatch):
    _on(monkeypatch)
    _insight("i1", ns="<script>alert(1)</script>")
    digest.run_digest()
    assert "<script>" not in mail[0][2] and "&lt;script&gt;" in mail[0][2]


def test_a_long_client_list_is_capped(mail, monkeypatch):
    _on(monkeypatch)
    for n in range(digest.MAX_CLIENTS_LISTED + 5):
        _insight(f"i{n}", ns=f"client{n:02d}")
    digest.run_digest()
    assert "and 5 more clients" in mail[0][2]
    assert len(_digested()) == digest.MAX_CLIENTS_LISTED + 5      # all are counted as mentioned, none is lost silently


def test_the_scheduler_registers_the_digest_only_when_both_flags_are_on(mail, monkeypatch):
    from unittest.mock import MagicMock
    from workflows import scheduler
    sched = MagicMock()
    scheduler._register_cortex_digest_job(sched)
    sched.add_job.assert_not_called()
    monkeypatch.setenv("CORTEX_DIGEST", "true")
    scheduler._register_cortex_digest_job(sched)
    sched.add_job.assert_not_called()
    _on(monkeypatch)
    monkeypatch.setenv("CORTEX_DIGEST_HOUR", "7")
    scheduler._register_cortex_digest_job(sched)
    assert sched.add_job.call_count == 1 and sched.add_job.call_args.kwargs["id"] == "claudeos_cortex_digest"


def test_the_digest_only_writes_its_own_marker():
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / "cortex" / "digest.py").read_text(encoding="utf-8").split('"""', 2)[2]      # code only
    writes = [ln.strip() for ln in text.splitlines() if "UPDATE " in ln or "INSERT " in ln or "DELETE " in ln]
    assert len(writes) == 1 and "UPDATE cortex_insights SET digested_at" in writes[0]
    for forbidden in ("connectors", "smtplib", "approvals", "dispatcher", "trigger_now"):
        assert forbidden not in text


# ---- API ----------------------------------------------------------------------------------------------------------

def _login(client, username, role, namespace=None):
    from core.auth import create_user
    if namespace:
        with get_db() as conn:
            conn.execute("INSERT OR IGNORE INTO namespaces (id, slug, display_name) VALUES (?, ?, ?)", (namespace, namespace, namespace))
    create_user(username, "Passw0rd!x1", role=role, namespace=namespace)
    r = client.post("/api/v1/auth/login", json={"username": username, "password": "Passw0rd!x1"})
    assert r.status_code == 200, r.json
    return {"Authorization": f"Bearer {r.json['access_token']}"}


def test_digest_api_is_admin_only_and_a_dry_run_by_default(client, auth_headers, mail, monkeypatch):
    _on(monkeypatch)
    _insight("i1")
    assert client.post("/api/v1/cortex/digest").status_code == 401
    for role, ns in (("operator", None), ("client", "acme"), ("viewer", "acme"), ("staff", None)):
        assert client.post("/api/v1/cortex/digest", headers=_login(client, f"u-{role}", role, ns), json={}).status_code == 403
    admin = auth_headers
    r = client.post("/api/v1/cortex/digest", headers=admin, json={})
    assert r.status_code == 200 and r.json["sent"] is False and r.json["insights"] == 1
    assert mail == [] and _digested() == set()
    r = client.post("/api/v1/cortex/digest", headers=admin, json={"dry_run": "false"})        # not an explicit false: still a dry run
    assert mail == []
    assert client.post("/api/v1/cortex/digest", headers=admin, json={"dry_run": False}).json["sent"] is True
    assert len(mail) == 1 and client.get("/api/v1/cortex/status", headers=admin).json["digest"] is True


# ---- the Insights page --------------------------------------------------------------------------------------------

def _page():
    import streamlit as st
    from dashboard._pages import _insights

    HOSTILE = "<img src=x onerror=alert(1)> [click](http://evil.example)"

    def row(iid, status, title="Ticket past its deadline: Printer", why=""):
        return {"id": iid * 36, "namespace": HOSTILE, "kind": "ticket_overdue", "fingerprint": "f", "severity": "high", "title": title,
                "detail": HOSTILE, "why": why, "next_step": "Reply to the client.", "source": "llm" if why else "rules", "status": status,
                "created_at": "2026-12-03T10:00:00Z", "updated_at": "2026-12-03T10:00:00Z", "decided_by": ""}

    ROWS = [row("1", "new", why=HOSTILE), row("2", "acknowledged"), row("3", "dismissed"), row("4", "resolved")]
    STATUS = {"enabled": st.session_state.get("_enabled", True), "llm": False, "digest": False, "llm_calls_today": 0, "llm_calls_limit": 24,
              "insights": {"new": 1, "acknowledged": 1, "dismissed": 1, "resolved": 1},
              "last_cycle": {"started_at": "2026-12-03T10:30:00Z", "signals": 7}}

    def api_get(path, timeout=3):
        return STATUS if path.startswith("/cortex/status") else {"insights": ROWS}

    def api_post(path, data=None, timeout=5, method="POST"):
        st.session_state.setdefault("_calls", []).append((method, path, data))
        if path == "/cortex/run":
            return {"signals": 7, "insights": [{"severity": "high", "namespace": "acme", "title": "T"}]}
        return {"id": "x"}

    _insights.render(api_get, api_post)


def _run(role, enabled=True):
    at = AppTest.from_function(_page, default_timeout=20)
    at.session_state["user_role"] = role
    at.session_state["_enabled"] = enabled
    return at.run()


def test_admin_sees_open_insights_history_and_counts():
    at = _run("admin")
    assert not at.exception
    assert [m.value for m in at.metric] == ["1", "1", "1", "1"]
    labels = [b.label for b in at.button]
    assert "Seen, I am on it" in labels and labels.count("Not a problem") == 2 and "Preview" in labels
    assert any(e.label.startswith("Dismissed") for e in at.expander) and any(e.label.startswith("Resolved") for e in at.expander)


def test_operator_can_decide_but_has_no_preview():
    at = _run("operator")
    assert "Seen, I am on it" in [b.label for b in at.button] and "Preview" not in [b.label for b in at.button]


@pytest.mark.parametrize("role", ["client", "viewer", "staff"])
def test_other_roles_see_nothing(role):
    at = _run(role)
    assert at.error and not at.button and not at.metric


def test_buttons_call_the_right_endpoints():
    at = _run("admin")
    next(b for b in at.button if b.label == "Seen, I am on it").click()
    at.run()
    assert at.session_state["_calls"][0][:2] == ("POST", "/cortex/insights/" + "1" * 36 + "/acknowledge")
    at = _run("admin")
    next(b for b in at.button if b.label == "Not a problem").click()
    at.run()
    assert at.session_state["_calls"][0][1].endswith("/dismiss")


def test_preview_is_a_dry_run():
    at = _run("admin")
    next(b for b in at.button if b.label == "Preview").click()
    at.run()
    assert at.session_state["_calls"][0] == ("POST", "/cortex/run", {"dry_run": True})


def test_untrusted_text_is_never_rendered_as_markdown_or_html():
    at = _run("admin")
    assert not at.markdown or all("<img" not in m.value and "evil.example" not in m.value for m in at.markdown)
    assert any("<img" in t.value for t in at.text) or any("<img" in c.value for c in at.caption)


def test_a_notice_shows_when_cortex_is_off():
    at = _run("admin", enabled=False)
    assert any("switched off" in i.value for i in at.info)
