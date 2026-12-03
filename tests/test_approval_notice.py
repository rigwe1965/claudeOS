"""Approval notice: an optional email when an agent's action waits for a person (core/approvals.py, core/notifications.py).

Off unless APPROVALS_NOTIFY=true. It never carries the action's input, never blocks or changes the request, and is
limited to one email per client every NOTIFY_COOLDOWN_S seconds. No mail server or MCP SDK is needed here: the mailer is
replaced by a recorder."""
import logging

import pytest

from core import approvals, notifications
from core.database import get_db

SECRET = "client-secret-ssn-123-45-6789"


@pytest.fixture()
def mail(fresh_db, monkeypatch):
    """Recorder in place of the mailer. Returns the list of (to, subject, body) that would have been sent."""
    sent = []
    monkeypatch.setattr(notifications, "send_async", lambda to, subject, body_html: sent.append((to, subject, body_html)))
    for var in ("APPROVALS_NOTIFY", "APPROVALS_NOTIFY_EMAIL", "NOTIFY_EMAIL", "APPROVALS_MAX_PENDING"):
        monkeypatch.delenv(var, raising=False)
    approvals._last_notified.clear()
    yield sent
    approvals._last_notified.clear()


def _enable(monkeypatch, to="owner@example.com"):
    monkeypatch.setenv("APPROVALS_NOTIFY", "true")
    monkeypatch.setenv("APPROVALS_NOTIFY_EMAIL", to)


def _ask(ns="acme", agent="support-agent", tool="mcp_crm_update_contact", data=None):
    return approvals.request(ns, agent, "run-1", tool, "crm", "update_contact", data or {"note": SECRET})


def _pending():
    with get_db() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM action_approvals WHERE status='pending'").fetchone()["n"]


def test_off_by_default_sends_nothing(mail):
    aid, _ = _ask()
    assert aid and _pending() == 1
    assert mail == []


@pytest.mark.parametrize("value", ["false", "0", "", "no", "off", "banana"])
def test_only_clear_yes_values_turn_it_on(mail, monkeypatch, value):
    monkeypatch.setenv("APPROVALS_NOTIFY", value)
    monkeypatch.setenv("APPROVALS_NOTIFY_EMAIL", "owner@example.com")
    _ask()
    assert mail == []


def test_on_sends_one_email_that_names_the_request_but_not_its_input(mail, monkeypatch):
    _enable(monkeypatch)
    aid, _ = _ask()
    assert len(mail) == 1
    to, subject, body = mail[0]
    assert to == "owner@example.com"
    assert "Approval waiting" in subject and "support-agent" in subject and "acme" in subject
    for expected in ("support-agent", "mcp_crm_update_contact", "acme", aid[:8], "1 action is waiting", "Approvals"):
        assert expected in body
    assert SECRET not in body and SECRET not in subject      # the input can hold client data
    assert "http" not in body and "<a " not in body          # no link, no approve button: approval happens in the app


def test_recipient_falls_back_to_notify_email_and_override_wins(mail, monkeypatch):
    monkeypatch.setenv("APPROVALS_NOTIFY", "true")
    monkeypatch.setenv("NOTIFY_EMAIL", "default@example.com")
    _ask(ns="a")
    monkeypatch.setenv("APPROVALS_NOTIFY_EMAIL", "approver@example.com")
    _ask(ns="b")
    assert [m[0] for m in mail] == ["default@example.com", "approver@example.com"]


def test_on_without_a_recipient_still_queues_and_says_why(mail, monkeypatch, caplog):
    monkeypatch.setenv("APPROVALS_NOTIFY", "true")
    with caplog.at_level(logging.WARNING, logger="claudeos.approvals"):
        aid, _ = _ask()
    assert aid and _pending() == 1 and mail == []
    assert "APPROVALS_NOTIFY is on" in caplog.text


def test_one_email_per_client_per_window_and_the_count_catches_up(mail, monkeypatch):
    _enable(monkeypatch)
    _ask(); _ask(); _ask()
    assert len(mail) == 1 and "1 action is waiting" in mail[0][2]
    approvals._last_notified["acme"] -= approvals.NOTIFY_COOLDOWN_S + 1     # the window passes
    _ask()
    assert len(mail) == 2 and "4 actions are waiting" in mail[1][2]


def test_each_client_has_its_own_window(mail, monkeypatch):
    _enable(monkeypatch)
    _ask(ns="acme"); _ask(ns="globex"); _ask(ns="acme")
    assert len(mail) == 2
    assert "acme" in mail[0][1] and "globex" in mail[1][1]


def test_a_refused_request_sends_nothing(mail, monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setenv("APPROVALS_MAX_PENDING", "1")
    _ask()
    approvals._last_notified.clear()
    aid, message = _ask()
    assert aid is None and "too many" in message.lower()
    assert len(mail) == 1


def test_a_mail_failure_never_changes_the_request(mail, monkeypatch, caplog):
    _enable(monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("smtp is down")
    monkeypatch.setattr(notifications, "notify_approval_waiting", boom)
    with caplog.at_level(logging.WARNING, logger="claudeos.approvals"):
        aid, message = _ask()
    assert aid and "NOT been run" in message and _pending() == 1
    assert "Approval notice failed" in caplog.text


def test_unconfigured_smtp_is_silent_with_the_real_mailer(fresh_db, monkeypatch):
    for var in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD", "NOTIFY_EMAIL", "APPROVALS_NOTIFY_EMAIL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("APPROVALS_NOTIFY", "true")
    monkeypatch.setenv("APPROVALS_NOTIFY_EMAIL", "owner@example.com")
    approvals._last_notified.clear()
    aid, _ = _ask()
    assert aid and _pending() == 1


def test_markup_and_line_breaks_in_names_cannot_break_the_email(mail, monkeypatch):
    _enable(monkeypatch)
    _ask(agent="<script>alert(1)</script>\r\nBcc: evil@example.com", tool="mcp_x_<b>y</b>")
    _, subject, body = mail[0]
    assert "\n" not in subject and "\r" not in subject
    assert "<script>" not in body and "&lt;script&gt;" in body
    assert "<b>y</b>" not in body


def test_the_real_email_is_built_with_the_real_mailer_path(fresh_db, monkeypatch):
    """No recorder here: capture what the template hands to the sender's thread-starting function."""
    captured = {}
    monkeypatch.setattr(notifications, "send_async", lambda **kw: captured.update(kw))
    notifications.notify_approval_waiting("owner@example.com", "acme", "agent", "mcp_a_b", "abcdef123456", 2, "2026-12-04T10:00:00Z")
    assert captured["to"] == "owner@example.com"
    assert "2 actions are waiting" in captured["body_html"] and "abcdef12" in captured["body_html"]
    assert "2026-12-04T10:00:00Z" in captured["body_html"] and "abcdef123456" not in captured["body_html"]
