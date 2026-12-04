"""Approval by email link (core/approval_links.py): off by default, GET never decides, tokens are bound and single use."""
from __future__ import annotations

import time

import pytest

from core import approvals, notifications
from core.database import get_db

SECRET = "client-secret-ssn-123-45-6789"


@pytest.fixture()
def env(fresh_db, monkeypatch):
    sent = []
    monkeypatch.setattr(notifications, "send_async", lambda to, subject, body_html: sent.append((to, subject, body_html)))
    for v in ("APPROVALS_NOTIFY", "APPROVALS_NOTIFY_EMAIL", "NOTIFY_EMAIL", "APPROVAL_EMAIL_LINKS", "APPROVAL_LINK_BASE_URL"):
        monkeypatch.delenv(v, raising=False)
    approvals._last_notified.clear()
    # what a "run once" does is replaced, so nothing outside is touched
    ran = []
    from core.tools import connectors
    monkeypatch.setattr(connectors, "run_approved", lambda name, inp, ns: (ran.append((name, inp)) or (True, "done")))
    yield {"sent": sent, "ran": ran, "mp": monkeypatch}
    approvals._last_notified.clear()


def _on(mp, base="https://os.example.com"):
    mp.setenv("APPROVALS_NOTIFY", "true")
    mp.setenv("APPROVALS_NOTIFY_EMAIL", "owner@example.com")
    mp.setenv("APPROVAL_EMAIL_LINKS", "true")
    mp.setenv("APPROVAL_LINK_BASE_URL", base)


def _ask(data=None):
    aid, _ = approvals.request("acme", "support-agent", "run-1", "mcp_crm_update", "crm", "update", data or {"note": SECRET})
    return aid


def _token_from(sent):
    body = sent[-1][2]
    i = body.index("/api/v1/approvals/link/") + len("/api/v1/approvals/link/")
    return body[i:body.index('"', i)]


def _status(aid):
    with get_db() as c:
        return c.execute("SELECT status FROM action_approvals WHERE id=?", (aid,)).fetchone()["status"]


def test_off_by_default_no_link(env):
    env["mp"].setenv("APPROVALS_NOTIFY", "true")
    env["mp"].setenv("APPROVALS_NOTIFY_EMAIL", "owner@example.com")
    _ask()
    assert env["sent"] and "approvals/link" not in env["sent"][0][2]


def test_link_in_email_without_input(env):
    _on(env["mp"])
    _ask()
    body = env["sent"][0][2]
    assert "https://os.example.com/api/v1/approvals/link/" in body and SECRET not in body


def test_unsafe_base_url_sends_no_link(env):
    _on(env["mp"], base="http://evil.example.com")
    _ask()
    assert "approvals/link" not in env["sent"][0][2]


def test_get_never_decides_and_shows_input(env, client):
    _on(env["mp"])
    aid = _ask()
    tok = _token_from(env["sent"])
    r = client.get(f"/api/v1/approvals/link/{tok}")
    assert r.status_code == 200 and SECRET in r.get_data(as_text=True)
    assert "Approve and run once" in r.get_data(as_text=True)
    assert _status(aid) == "pending" and env["ran"] == []
    assert "no-referrer" in r.headers["Referrer-Policy"] and r.headers["Cache-Control"] == "no-store"


def test_post_approve_runs_once_only(env, client):
    _on(env["mp"])
    aid = _ask()
    tok = _token_from(env["sent"])
    r = client.post(f"/api/v1/approvals/link/{tok}/approve")
    assert r.status_code == 200 and "Approved and run once" in r.get_data(as_text=True)
    assert _status(aid) == "executed" and len(env["ran"]) == 1
    again = client.post(f"/api/v1/approvals/link/{tok}/approve")
    assert again.status_code == 409 and len(env["ran"]) == 1
    with get_db() as c:
        who = c.execute("SELECT decided_by FROM action_approvals WHERE id=?", (aid,)).fetchone()["decided_by"]
    assert who.startswith("email-link (")


def test_post_deny_runs_nothing(env, client):
    _on(env["mp"])
    aid = _ask()
    tok = _token_from(env["sent"])
    assert client.post(f"/api/v1/approvals/link/{tok}/deny").status_code == 200
    assert _status(aid) == "denied" and env["ran"] == []


def test_forged_tampered_and_expired_tokens_refused(env, client):
    _on(env["mp"])
    aid = _ask()
    tok = _token_from(env["sent"])
    a, exp, sig = tok.split(".")
    bad = [f"{a}.{exp}.{'0' * 64}", f"{a}.{int(exp) + 5}.{sig}", "garbage", f"{'a' * 36}.{exp}.{sig}", f"{a}.1.{sig}"]
    for b in bad:
        assert client.post(f"/api/v1/approvals/link/{b}/approve").status_code == 404, b
    from core import approval_links
    old = approval_links.make_token(aid, approvals.get(aid)["input_hash"], int(time.time()) - 10)
    assert client.get(f"/api/v1/approvals/link/{old}").status_code == 404
    assert _status(aid) == "pending" and env["ran"] == []


def test_token_dies_if_stored_input_changes(env, client):
    _on(env["mp"])
    aid = _ask()
    tok = _token_from(env["sent"])
    with get_db() as c:
        c.execute("UPDATE action_approvals SET input_hash='x'*0 || 'changed' WHERE id=?", (aid,))
    assert client.post(f"/api/v1/approvals/link/{tok}/approve").status_code == 404
    assert env["ran"] == []


def test_switched_off_later_link_is_dead(env, client):
    _on(env["mp"])
    _ask()
    tok = _token_from(env["sent"])
    env["mp"].setenv("APPROVAL_EMAIL_LINKS", "false")
    assert client.get(f"/api/v1/approvals/link/{tok}").status_code == 404


def test_page_escapes_input(env, client):
    _on(env["mp"])
    _ask({"note": "<script>alert(1)</script>"})
    tok = _token_from(env["sent"])
    html = client.get(f"/api/v1/approvals/link/{tok}").get_data(as_text=True)
    assert "<script>alert" not in html and "&lt;script&gt;" in html
