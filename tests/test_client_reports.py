"""Scheduled client reports (core/client_reports.py, /api/v1/client-reports/*, the Client Reports tab, the Approvals page).

A report is built from one client's own records and waits for a person's approval. Nothing is emailed before that, and nothing is
emailed at all if the approval is denied, expires, or the switch is off. These tests use a fake mailer, so no mail ever leaves."""
from datetime import datetime, timedelta, timezone

import pytest

from core import approvals, tz
from core import client_reports as cr
from core.auth import create_user
from core.database import get_db

TO = "client@example.com"
BERLIN = "Europe/Berlin"


class Mailer:
    def __init__(self):
        self.sent, self.ok, self.configured = [], True, True

    def send_email(self, to, subject, body_html):
        self.sent.append((to, subject, body_html))
        return self.ok


@pytest.fixture()
def rp(fresh_db, monkeypatch):
    """Reports on, Berlin as the zone, a fake mailer that looks configured."""
    from agents.registry import seed_from_directory
    seed_from_directory()
    for name in ("CLIENT_REPORTS", "APPROVALS_MAX_PENDING", "APPROVALS_TTL_H", "APPROVALS_NOTIFY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLIENT_REPORTS", "true")
    monkeypatch.setattr(tz, "effective", lambda refresh=False: BERLIN)
    mail = Mailer()
    from core import notifications
    monkeypatch.setattr(notifications, "send_email", mail.send_email)
    monkeypatch.setattr(notifications, "_is_configured", lambda: mail.configured)
    _ns("acme", "Acme Corp"), _ns("other", "Other Ltd")
    return mail


def _ns(slug, name=None):
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO namespaces (id, slug, display_name) VALUES (?,?,?)", (slug, slug, name or slug))


def _on(ns="acme", **kw):
    return cr.save_settings(ns, {"enabled": True, "recipient": TO, **kw}, "root")


def _inside(freq="weekly", hours=1):
    per = cr.period_for(freq)
    return (datetime.strptime(per["start"], "%Y-%m-%d %H:%M:%S") + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


def _run(ns="acme", agent="briefing-agent", status="done", when=None, triggered_by="user", error=None, deleted=False):
    with get_db() as conn:
        aid = conn.execute("SELECT id FROM agents WHERE name=?", (agent,)).fetchone()["id"]
        conn.execute("INSERT INTO agent_runs (id, agent_id, namespace, input, status, triggered_by, error, created_at, deleted_at) VALUES (lower(hex(randomblob(8))),?,?,?,?,?,?,?,?)",
                     (aid, ns, "{}", status, triggered_by, error, when or _inside(), "2026-01-01" if deleted else None))


def _out(ns="acme", title="Quarterly review", when=None, deleted=False):
    with get_db() as conn:
        conn.execute("INSERT INTO outputs (id, namespace, type, title, content, created_at, deleted_at) VALUES (lower(hex(randomblob(8))),?,?,?,?,?,?)",
                     (ns, "report", title, "x", when or _inside(), "2026-01-01" if deleted else None))


def _flow(ns="acme", name="Weekly sweep", ok=2, bad=0, when=None):
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO workflows (id, name, display_name, trigger_type, trigger_spec, steps, namespace) VALUES (?,?,?,?,?,?,?)",
                     (f"wf-{name}", name, name, "manual", "{}", "[]", ns))
        for i in range(ok + bad):
            conn.execute("INSERT INTO workflow_runs (id, workflow_id, status, started_at) VALUES (?,?,?,?)",
                         (f"{name}-{i}", f"wf-{name}", "done" if i < ok else "failed", when or _inside()))


def _approval(report):
    return approvals.get(report["approval_id"])


# ---- settings --------------------------------------------------------------------------------------------------------

def test_settings_default_to_off_and_save(rp):
    assert cr.get_settings("acme")["enabled"] is False
    s = _on(frequency="monthly", send_day=5, hour=9)
    assert (s["enabled"], s["frequency"], s["send_day"], s["hour"], s["recipient"]) == (True, "monthly", 5, 9, TO)
    assert [c["namespace"] for c in cr.all_settings()] == ["acme", "other"]


@pytest.mark.parametrize("body", [
    {"enabled": "yes"}, {"frequency": "daily"}, {"send_day": 7}, {"send_day": True}, {"hour": 24}, {"hour": -1},
    {"frequency": "monthly", "send_day": 0}, {"frequency": "monthly", "send_day": 29}, {"recipient": "not-an-email"},
    {"recipient": "a@b.com\nBcc: x@y.com"}, {"recipient": "a b@c.com"}, {"recipient": "x@y"}, {"recipient": "a@b.com, c@d.com"},
    {"enabled": True, "recipient": ""},
])
def test_bad_settings_are_refused(rp, body):
    with pytest.raises(cr.ReportError):
        cr.save_settings("acme", body, "root")
    assert cr.get_settings("acme")["enabled"] is False


def test_settings_for_an_unknown_client_and_the_audit_never_holds_the_address(rp):
    with pytest.raises(cr.ReportError) as exc:
        cr.save_settings("ghost", {"recipient": TO}, "root")
    assert exc.value.status == 404
    _on()
    with get_db() as conn:
        detail = conn.execute("SELECT detail FROM auth_events WHERE event_type='client_report_settings'").fetchone()["detail"]
    assert TO not in detail


# ---- the period ------------------------------------------------------------------------------------------------------

def test_the_week_and_the_month_are_whole_days_in_the_local_zone(monkeypatch):
    monkeypatch.setattr(tz, "effective", lambda refresh=False: BERLIN)        # the computer's own zone must not matter
    now = datetime(2026, 12, 4, 10, 0, tzinfo=timezone.utc)             # a Friday
    w = cr.period_for("weekly", now)
    assert (w["start"], w["end"]) == ("2026-11-26 23:00:00", "2026-12-03 23:00:00")      # Berlin midnight is 23:00 UTC in winter
    assert w["label"] == "27 November 2026 to 03 December 2026"
    m = cr.period_for("monthly", now)
    assert (m["start"], m["end"]) == ("2026-10-31 23:00:00", "2026-11-30 23:00:00") and m["label"] == "01 November 2026 to 30 November 2026"


def test_a_week_that_crosses_the_clock_change_still_starts_and_ends_at_local_midnight(monkeypatch):
    monkeypatch.setattr(tz, "effective", lambda refresh=False: BERLIN)        # the computer's own zone must not matter
    w = cr.period_for("weekly", datetime(2026, 10, 28, 10, 0, tzinfo=timezone.utc))      # Berlin changes clocks on 25 October
    assert (w["start"], w["end"]) == ("2026-10-20 22:00:00", "2026-10-27 23:00:00")


def test_the_january_month_reaches_back_over_the_new_year(monkeypatch):
    monkeypatch.setattr(tz, "effective", lambda refresh=False: BERLIN)        # the computer's own zone must not matter
    m = cr.period_for("monthly", datetime(2027, 1, 10, 10, 0, tzinfo=timezone.utc))
    assert m["label"] == "01 December 2026 to 31 December 2026"


# ---- what goes in a report -------------------------------------------------------------------------------------------

def test_only_this_clients_work_in_this_period_is_counted(rp):
    per = cr.period_for("weekly")
    _run(agent="briefing-agent"), _run(agent="briefing-agent"), _run(agent="writing-agent")
    _run(status="failed", error="secret stack trace sk-ant-xyz")
    _run(ns="other", agent="research-agent")                                              # another client
    _run(when="2000-01-01 00:00:00")                                                      # long ago
    _run(deleted=True)                                                                    # soft-deleted
    _run(triggered_by="eval")
    _run(status="running")
    _out(title="Quarterly review"), _out(ns="other", title="Other client secret plan"), _out(deleted=True, title="Deleted one")
    _flow(ok=2, bad=1), _flow(ns="other", name="Other routine")
    f = cr.gather("acme", per["start"], per["end"])
    assert sorted(a["ok"] for a in f["agents"]) == [1, 2] and len(f["agents"]) == 2
    assert sum(a["bad"] for a in f["agents"]) == 1
    assert f["outputs"] == ["Quarterly review"] and f["n_outputs"] == 1
    assert [(w["workflow"], w["ok"], w["bad"]) for w in f["workflows"]] == [("Weekly sweep", 2, 1)]


def test_the_period_is_start_inclusive_and_end_exclusive_and_reads_both_timestamp_formats(rp):
    per = cr.period_for("weekly")
    _run(when=per["start"])                                                               # exactly at the start: in
    _run(when=per["end"])                                                                 # exactly at the end: out
    _run(when=per["start"].replace(" ", "T") + "Z")                                       # the other stored format: in
    assert sum(a["ok"] for a in cr.gather("acme", per["start"], per["end"])["agents"]) == 2


def test_the_text_has_no_money_no_errors_and_nothing_to_report_makes_no_draft(rp):
    per = cr.period_for("weekly")
    _run(), _run(status="failed", error="Traceback sk-ant-secret"), _out(title="Plan"), _flow(ok=3)
    subject, body = cr.render("Acme Corp", per["label"], cr.gather("acme", per["start"], per["end"]))
    assert subject == f"Your work summary: {per['label']}" and "Acme Corp" in body
    assert "Work completed: 1 task" in body and "Deliverables saved: 1" in body and "ran 3 times" in body and "1 task did not finish" in body
    for word in ("$", "cost", "token", "Traceback", "sk-ant", "model"):
        assert word.lower() not in body.lower(), word
    assert cr.render("Acme Corp", per["label"], cr.gather("other", per["start"], per["end"])) is None


# ---- queueing and approval -------------------------------------------------------------------------------------------

def test_a_draft_waits_in_the_approval_queue_and_nothing_is_sent(rp):
    _on(), _run(), _out()
    rep = cr.queue("acme", "root")
    assert rep["status"] == "queued" and rep["recipient"] == TO
    ap = _approval(rep)
    assert (ap["server"], ap["tool"], ap["status"], ap["namespace"]) == ("@reports", "send_client_report", "pending", "acme")
    assert ap["tool_input"] == {"report_id": rep["id"], "to": TO, "subject": rep["subject"], "body": rep["body"]}
    assert rp.sent == []


def test_approving_sends_exactly_the_shown_text_once_and_escapes_it(rp):
    _on(), _run(), _out(title="<script>alert(1)</script> plan")
    rep = cr.queue("acme", "root")
    ap = _approval(rep)
    done = approvals.decide(ap["id"], True, "root", seen_hash=ap["input_hash"])
    assert done["status"] == "executed" and "Sent to" in done["result_text"]
    (to, subject, html_body), = rp.sent
    assert (to, subject) == (TO, rep["subject"])
    assert "<script>" not in html_body and "&lt;script&gt;" in html_body
    assert cr.get_report(rep["id"])["status"] == "sent"
    with pytest.raises(approvals.ApprovalError):                                          # a second click sends nothing
        approvals.decide(ap["id"], True, "root", seen_hash=ap["input_hash"])
    assert len(rp.sent) == 1


def test_a_denied_or_expired_draft_is_never_sent(rp):
    _on(), _run()
    rep = cr.queue("acme", "root")
    approvals.decide(rep["approval_id"], False, "root")
    assert cr.get_report(rep["id"])["status"] == "denied"
    _run(when=_inside(hours=2))
    rep2 = cr.queue("acme", "root")                                                       # a denied period may be drafted again by hand
    with get_db() as conn:
        conn.execute("UPDATE action_approvals SET expires_at='2000-01-01T00:00:00Z' WHERE id=?", (rep2["approval_id"],))
    assert cr.get_report(rep2["id"])["status"] == "expired"
    with pytest.raises(approvals.ApprovalError):
        approvals.decide(rep2["approval_id"], True, "root", seen_hash=_approval(rep2)["input_hash"])
    assert rp.sent == []


def test_an_unset_mail_account_or_a_refusing_server_sends_nothing_and_says_so(rp):
    _on(), _run()
    rp.configured = False
    rep = cr.queue("acme", "root")
    done = approvals.decide(rep["approval_id"], True, "root", seen_hash=_approval(rep)["input_hash"])
    assert done["status"] == "failed" and "not set up" in done["result_text"] and rp.sent == []
    assert cr.get_report(rep["id"])["status"] == "failed"
    rp.configured, rp.ok = True, False
    rep2 = cr.queue("acme", "root")                                                       # a failed period can be drafted again
    done2 = approvals.decide(rep2["approval_id"], True, "root", seen_hash=_approval(rep2)["input_hash"])
    assert done2["status"] == "failed" and "did not accept" in done2["result_text"]


def test_switching_it_off_stops_an_approved_draft_from_sending(rp, monkeypatch):
    _on(), _run()
    rep = cr.queue("acme", "root")
    monkeypatch.setenv("CLIENT_REPORTS", "false")
    done = approvals.decide(rep["approval_id"], True, "root", seen_hash=_approval(rep)["input_hash"])
    assert done["status"] == "failed" and "switched off" in done["result_text"] and rp.sent == []


def test_nothing_to_report_makes_a_skipped_row_and_no_approval(rp):
    _on()
    rep = cr.queue("acme", "root")
    assert rep["status"] == "skipped" and rep["approval_id"] == "" and "Nothing to report" in rep["note"]
    assert approvals.list_approvals() == [] and rp.sent == []


def test_a_period_already_waiting_or_sent_cannot_be_drafted_again_but_a_failed_one_can(rp):
    _on(), _run()
    first = cr.queue("acme", "root")
    with pytest.raises(cr.ReportError) as exc:
        cr.queue("acme", "root")
    assert exc.value.status == 409
    approvals.decide(first["approval_id"], True, "root", seen_hash=_approval(first)["input_hash"])
    with pytest.raises(cr.ReportError):
        cr.queue("acme", "root")                                                          # sent: still no second one


def test_a_full_approval_queue_skips_the_draft_instead_of_flooding(rp, monkeypatch):
    monkeypatch.setenv("APPROVALS_MAX_PENDING", "1")
    approvals.request("acme", "x", "r", "t", "srv", "t", {"a": 1})
    _on(), _run()
    rep = cr.queue("acme", "root")
    assert rep["status"] == "skipped" and "Not queued" in rep["note"]


def test_queue_needs_the_switch_and_a_good_recipient(rp, monkeypatch):
    with pytest.raises(cr.ReportError):
        cr.queue("acme", "root")                                                          # no recipient yet
    _on(), _run()
    monkeypatch.setenv("CLIENT_REPORTS", "false")
    with pytest.raises(cr.ReportError) as exc:
        cr.queue("acme", "root")
    assert exc.value.status == 404


@pytest.mark.parametrize("change", [
    {"to": None},                                                                         # a missing field
    {"cc": "z@y.com"},                                                                    # an extra one
    {"to": "a@b.com\nBcc: z@y.com"},   # header injection in the address
    {"subject": "s\nBcc: z@y.com"},    # header injection in the subject
    {"subject": "s\rBcc: z@y.com"},
    {"to": "nope"},
    {"subject": ""},
    {"body": ""},
    {"report_id": 5},
])
def test_a_tampered_stored_input_is_refused_even_if_someone_approved_it(rp, change):
    _on(), _run()
    rep = cr.queue("acme", "root")                                                        # a real queued report, so only the changed field can be the reason
    ti = {"report_id": rep["id"], "to": TO, "subject": rep["subject"], "body": rep["body"]}
    for key, value in change.items():
        if value is None:
            ti.pop(key)
        else:
            ti[key] = value
    ok, text = cr.run_action("send_client_report", ti, "acme")
    assert ok is False and text.startswith("Refused") and rp.sent == []
    good = {"report_id": rep["id"], "to": TO, "subject": rep["subject"], "body": rep["body"]}
    assert cr.run_action("send_client_report", good, "acme")[0] is True                   # the untouched one does go (proves the refusal was the change)


def test_a_report_of_another_client_or_an_unknown_one_is_refused(rp):
    _on(), _run()
    rep = cr.queue("acme", "root")
    ti = {"report_id": rep["id"], "to": TO, "subject": rep["subject"], "body": rep["body"]}
    assert cr.run_action("send_client_report", ti, "other")[0] is False
    assert cr.run_action("send_client_report", {**ti, "report_id": "nope"}, "acme")[0] is False
    assert cr.run_action("something_else", ti, "acme")[0] is False
    assert rp.sent == []


# ---- the schedule ----------------------------------------------------------------------------------------------------

def _at(weekday_offset=0, hour=9):
    """A moment in Berlin: Friday 4 December 2026 plus some days, at the given local hour, as UTC."""
    return datetime(2026, 12, 4 + weekday_offset, hour - 1, 30, tzinfo=timezone.utc)


def test_the_hourly_check_drafts_on_the_day_from_the_hour_and_only_once(rp):
    _on(send_day=4, hour=8)                                                               # Friday, from 08:00
    _run(when=_inside())
    assert cr.scheduled_tick(_at(hour=7)) == 0                                            # too early
    assert cr.scheduled_tick(_at(-1, hour=9)) == 0                                        # a Thursday
    assert cr.scheduled_tick(_at(hour=9)) == 1
    assert cr.scheduled_tick(_at(hour=10)) == 0                                           # the same period is not drafted twice
    assert [r["created_by"] for r in cr.list_reports("acme")] == ["schedule"]


def test_a_draft_denied_a_moment_ago_can_be_redrafted_by_hand_at_once(rp):
    _on(), _run()
    first = cr.queue("acme", "root")
    approvals.decide(first["approval_id"], False, "root")                     # nobody has looked at the report list since
    second = cr.queue("acme", "root")
    assert second["status"] == "queued" and second["id"] != first["id"]


def test_a_period_you_denied_is_not_drafted_again_by_the_schedule(rp):
    _on(send_day=4, hour=8)
    _run(when=_inside())
    assert cr.scheduled_tick(_at(hour=9)) == 1
    approvals.decide(cr.list_reports("acme")[0]["approval_id"], False, "root")
    assert cr.scheduled_tick(_at(hour=10)) == 0 and cr.scheduled_tick(_at(hour=11)) == 0       # it does not nag
    assert len(cr.list_reports("acme")) == 1


def test_the_hourly_check_follows_the_switches(rp, monkeypatch):
    _run()
    cr.save_settings("acme", {"enabled": False, "recipient": TO, "send_day": 4, "hour": 8}, "root")
    assert cr.scheduled_tick(_at()) == 0                                                  # a client that is off
    _on(send_day=4, hour=8)
    monkeypatch.setenv("CLIENT_REPORTS", "false")
    assert cr.scheduled_tick(_at()) == 0                                                  # the master switch is off
    assert cr.list_reports() == []


def test_a_monthly_report_comes_on_its_day_and_covers_the_month_before(rp):
    _on(frequency="monthly", send_day=4, hour=8)
    with get_db() as conn:
        aid = conn.execute("SELECT id FROM agents WHERE name='briefing-agent'").fetchone()["id"]
        conn.execute("INSERT INTO agent_runs (id, agent_id, namespace, input, status, created_at) VALUES ('m1',?,?,?,?,?)", (aid, "acme", "{}", "done", "2026-11-15 12:00:00"))
    assert cr.scheduled_tick(_at(-1, hour=9)) == 0                                        # the 3rd
    assert cr.scheduled_tick(_at(hour=9)) == 1                                            # the 4th
    assert "01 November 2026 to 30 November 2026" in cr.list_reports("acme")[0]["subject"]


def test_one_clients_failure_does_not_stop_the_others(rp, monkeypatch):
    _on("acme", send_day=4, hour=8), _on("other", send_day=4, hour=8)
    _run(), _run(ns="other")
    real = cr.queue

    def flaky(ns, *a, **k):
        if ns == "acme":
            raise RuntimeError("boom")
        return real(ns, *a, **k)
    monkeypatch.setattr(cr, "queue", flaky)
    assert cr.scheduled_tick(_at()) == 1


def test_the_job_is_registered_only_when_the_switch_is_on(rp, monkeypatch):
    from workflows import scheduler
    scheduler.shutdown_scheduler()
    sched = scheduler.init_scheduler()
    try:
        assert sched.get_job("claudeos_client_reports") is not None
    finally:
        scheduler.shutdown_scheduler()
    monkeypatch.setenv("CLIENT_REPORTS", "false")
    sched = scheduler.init_scheduler()
    try:
        assert sched.get_job("claudeos_client_reports") is None
    finally:
        scheduler.shutdown_scheduler()


# ---- the API ---------------------------------------------------------------------------------------------------------

def _login(client, name, role, ns=None):
    create_user(name, "Passw0rd!x", role=role, namespace=ns)
    r = client.post("/api/v1/auth/login", json={"username": name, "password": "Passw0rd!x"})
    return {"Authorization": f"Bearer {r.json['access_token']}"}


def test_roles(client, rp):
    assert client.get("/api/v1/client-reports/settings").status_code == 401
    admin, operator = _login(client, "root", "admin"), _login(client, "olga", "operator")
    cora, vic = _login(client, "cora", "client", "acme"), _login(client, "vic", "viewer", "acme")
    for who in (cora, vic):
        assert client.get("/api/v1/client-reports/settings", headers=who).status_code == 403
        assert client.get("/api/v1/client-reports/acme/preview", headers=who).status_code == 403
        assert client.post("/api/v1/client-reports/acme/generate", headers=who).status_code == 403
    assert client.get("/api/v1/client-reports/settings", headers=operator).status_code == 200
    assert client.get("/api/v1/client-reports/acme/preview", headers=operator).status_code == 200
    assert client.put("/api/v1/client-reports/settings/acme", json={"enabled": False}, headers=operator).status_code == 403
    assert client.post("/api/v1/client-reports/acme/generate", headers=operator).status_code == 403
    assert client.get("/api/v1/client-reports/settings", headers=admin).json["clients"][0]["namespace"] == "acme"


def test_while_off_only_the_settings_page_answers(client, rp, monkeypatch):
    monkeypatch.setenv("CLIENT_REPORTS", "false")
    admin = _login(client, "root", "admin")
    assert client.get("/api/v1/client-reports/settings", headers=admin).json == {"enabled": False, "clients": []}
    assert client.get("/api/v1/client-reports", headers=admin).status_code == 404
    assert client.get("/api/v1/client-reports/acme/preview", headers=admin).status_code == 404
    assert client.post("/api/v1/client-reports/acme/generate", headers=admin).status_code == 404
    assert client.put("/api/v1/client-reports/settings/acme", json={"enabled": False}, headers=admin).status_code == 404


def test_settings_preview_generate_and_the_approval_appears(client, rp):
    admin = _login(client, "root", "admin")
    assert client.put("/api/v1/client-reports/settings/acme", json={"enabled": True}, headers=admin).status_code == 400       # no recipient
    assert client.put("/api/v1/client-reports/settings/ghost", json={"recipient": TO}, headers=admin).status_code == 404
    assert client.put("/api/v1/client-reports/settings/acme", json={"enabled": True, "recipient": TO}, headers=admin).status_code == 200
    _run(), _out(title="Plan")
    pv = client.get("/api/v1/client-reports/acme/preview", headers=admin).json
    assert pv["nothing_to_report"] is False and "Plan" in pv["body"] and cr.list_reports() == []            # a preview saves nothing
    assert client.get("/api/v1/client-reports/ghost/preview", headers=admin).status_code == 404
    r = client.post("/api/v1/client-reports/acme/generate", headers=admin)
    assert r.status_code == 202 and r.json["status"] == "queued"
    assert client.post("/api/v1/client-reports/acme/generate", headers=admin).status_code == 409
    waiting = client.get("/api/v1/approvals?status=pending", headers=admin).json["approvals"]
    assert [a["server"] for a in waiting] == ["@reports"]
    rows = client.get("/api/v1/client-reports?namespace=acme", headers=admin).json["reports"]
    assert [x["status"] for x in rows] == ["queued"] and rp.sent == []
    a = waiting[0]
    ok = client.post(f"/api/v1/approvals/{a['id']}/approve", json={"input_hash": a["input_hash"]}, headers=admin)
    assert ok.status_code == 200 and ok.json["status"] == "executed" and len(rp.sent) == 1


# ---- the pages -------------------------------------------------------------------------------------------------------

def _approval_page():
    import streamlit as st
    from dashboard._pages import _approvals
    _approvals._one(lambda *a, **k: {}, st.session_state["_a"], can_decide=True)


def test_the_approvals_page_shows_the_report_as_an_email():
    pytest.importorskip("streamlit.testing.v1")
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_function(_approval_page, default_timeout=20)
    at.session_state["_a"] = {"id": "a1", "tool_name": "client_report_send", "namespace": "acme", "agent_name": "client-reports", "requested_at": "t", "expires_at": "t",
                              "status": "pending", "server": "@reports", "input_hash": "h", "decided_by": "", "decided_at": "", "decision_note": "", "result_text": "",
                              "tool_input": {"report_id": "r", "to": TO, "subject": "Your work summary", "body": "Work completed: 1 task"}}
    at.run()
    assert not at.exception
    assert any(t.value == f"To: {TO}" for t in at.text) and any("sent once" in m.value for m in at.markdown)
    assert [b.label for b in at.button] == ["Send it once", "Deny"]


def _reports_page():
    import streamlit as st
    from dashboard._pages import _observability

    answers = st.session_state.get("_a")

    def api_get(path, timeout=3):
        return answers.get(path.split("?")[0]) if isinstance(answers, dict) else answers

    def api_post(path, data=None, timeout=5, method="POST"):
        return {"status": "queued"}
    _observability._render_client_reports(api_get, api_post, st.session_state.get("_role", "admin"))


def _page(answers, role="admin"):
    pytest.importorskip("streamlit.testing.v1")
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_function(_reports_page, default_timeout=20)
    at.session_state["_a"], at.session_state["_role"] = answers, role
    return at.run()


CLIENTS = {"enabled": True, "clients": [{"namespace": "acme", "enabled": True, "frequency": "weekly", "send_day": 4, "hour": 8, "recipient": TO},
                                        {"namespace": "<b>x</b>", "enabled": False, "frequency": "monthly", "send_day": 3, "hour": 9, "recipient": ""}]}


def test_the_tab_says_so_when_off_and_survives_odd_answers():
    off = _page({"/client-reports/settings": {"enabled": False, "clients": []}})
    assert not off.exception and any("switched off" in i.value for i in off.info) and len(off.button) == 0
    assert not _page(None).exception and not _page({"/client-reports/settings": {"nonsense": 1}}).exception
    assert not _page({"/client-reports/settings": {"enabled": True, "clients": []}}).exception


def test_the_tab_lists_clients_and_only_an_admin_gets_the_form():
    answers = {"/client-reports/settings": CLIENTS, "/client-reports": {"reports": [{"created_at": "t", "status": "queued", "subject": "s", "note": ""}]}}
    admin = _page(answers)
    assert not admin.exception and len(admin.dataframe) >= 2
    assert [b.label for b in admin.button] == ["Preview the next report", "Save", "Draft the last period now"]
    op = _page(answers, role="operator")
    assert not op.exception and [b.label for b in op.button] == ["Preview the next report"]
