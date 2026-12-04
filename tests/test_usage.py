"""Usage ledger and spend limits (core/usage.py, /api/v1/usage/*, the Spend and Limits tab).

The ledger is passive and never breaks a call. Limits and alerts are off by default. Enforcement stops a call BEFORE anything is spent, and a
broken meter lets calls through. Alerts go out once, carry amounts and a client name only, and never block a run."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from core import usage
from core.auth import create_user
from core.database import get_db

ROOT = Path(__file__).resolve().parent.parent
SONNET, HAIKU = "claude-sonnet-5-5", "claude-haiku-5-5"


@pytest.fixture()
def u(fresh_db, monkeypatch):
    for name in ("USAGE_LEDGER", "USAGE_BUDGET_ENFORCE", "USAGE_ALERTS", "USAGE_WARN_PCT", "USAGE_ALERT_EMAIL", "NOTIFY_EMAIL",
                 "CLAUDE_PRICE_IN_PER_MTOK", "CLAUDE_PRICE_OUT_PER_MTOK"):
        monkeypatch.delenv(name, raising=False)
    usage._last_alert_check.clear()
    return monkeypatch


def _ns(slug):
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO namespaces (id, slug, display_name) VALUES (?, ?, ?)", (slug, slug, slug))


def _rec(ns="acme", cost_tokens=1_000_000, model=SONNET, source="agent", **kw):
    usage.record(namespace=ns, source=source, model=model, tokens_in=cost_tokens, tokens_out=0, **kw)


def _rows(**where):
    with get_db() as conn:
        sql = "SELECT * FROM llm_usage" + "".join(f"{' WHERE' if i == 0 else ' AND'} {k}=?" for i, k in enumerate(where))
        return [dict(r) for r in conn.execute(sql, tuple(where.values())).fetchall()]


def _response(model=SONNET, tin=10, tout=5, cache_read=0, cache_write=0, text="hi"):
    return SimpleNamespace(
        model=model, stop_reason="end_turn", content=[SimpleNamespace(type="text", text=text)],
        usage=SimpleNamespace(input_tokens=tin, output_tokens=tout, cache_read_input_tokens=cache_read, cache_creation_input_tokens=cache_write))


class Mail(list):
    ok = True


@pytest.fixture()
def mail(u, monkeypatch):
    """Capture alert mail and run the background send inline."""
    sent = Mail()
    monkeypatch.setattr("core.notifications.send_email", lambda to, subject, body: (sent.append((to, subject, body)), sent.ok)[1])

    class Inline:
        def __init__(self, target=None, **kw):
            self.target = target

        def start(self):
            self.target()
    monkeypatch.setattr(usage.threading, "Thread", Inline)
    return sent


# ---- the ledger ------------------------------------------------------------------------------------------------------

def test_cost_is_exact_per_model(u):
    sonnet_in, sonnet_out = usage.cost_of(SONNET, 1_000_000, 0), usage.cost_of(SONNET, 0, 1_000_000)
    assert (sonnet_in, sonnet_out) == (2.0, 10.0)
    assert usage.cost_of(HAIKU, 1_000_000, 1_000_000) == pytest.approx(0.60)       # not priced at the default model's rate


def test_cached_tokens_use_the_published_multipliers(u):
    assert usage.cost_of(SONNET, 0, 0, cache_read=1_000_000) == pytest.approx(0.2)
    assert usage.cost_of(SONNET, 0, 0, cache_write=1_000_000) == pytest.approx(2.5)


def test_an_unknown_model_is_never_priced_cheaper(u):
    assert usage.cost_of("claude-made-up", 1_000_000, 0) >= usage.cost_of(SONNET, 1_000_000, 0)


def test_record_writes_one_row(u):
    usage.record(namespace="acme", source="agent", model=SONNET, tokens_in=1000, tokens_out=500, agent="briefing", run_id="r1")
    (row,) = _rows()
    assert (row["namespace"], row["source"], row["agent"], row["run_id"], row["model"]) == ("acme", "agent", "briefing", "r1", SONNET)
    assert (row["tokens_in"], row["tokens_out"]) == (1000, 500)
    assert row["cost_usd"] == pytest.approx(0.002 + 0.005)


def test_ledger_can_be_switched_off(u):
    u.setenv("USAGE_LEDGER", "false")
    _rec()
    assert _rows() == []


def test_record_never_raises_even_if_the_database_fails(u):
    with patch("core.usage.get_db", side_effect=RuntimeError("disk full")):
        _rec()                                              # must not raise
        usage.record_response(_response(), namespace="acme", source="agent")


def test_a_response_that_is_not_a_real_sdk_object_records_zeros_not_junk(u):
    usage.record_response(MagicMock(), namespace="acme", source="agent", model=SONNET)
    (row,) = _rows()
    assert row["tokens_in"] == 0 and row["tokens_out"] == 0 and row["model"] == SONNET


def test_the_model_that_answered_is_the_one_priced(u):
    usage.record_response(_response(model=HAIKU, tin=1_000_000, tout=0), namespace="acme", source="eval", model=SONNET)
    assert _rows()[0]["model"] == HAIKU and _rows()[0]["cost_usd"] == pytest.approx(0.10)


# ---- every call site records -----------------------------------------------------------------------------------------

def _agent_run(prompt="hi"):
    from agents import executor
    from agents.registry import get_by_name, seed_from_directory
    seed_from_directory()
    agent_id = get_by_name("briefing-agent").id
    return agent_id, executor.create_run_record(agent_id=agent_id, namespace="acme", prompt=prompt, context={}, session_id=None,
                                                triggered_by="test", workflow_run_id=None)


def _execute(client, run_id, agent_id):
    from agents import executor
    with patch.object(executor, "_get_client", return_value=client):
        return executor.execute(run_id=run_id, agent_name="briefing-agent", system_prompt="s", prompt="hi", namespace="acme", model=SONNET,
                                max_tokens=100, temperature=0.5, context={}, session_id=None, triggered_by="test", workflow_run_id=None,
                                save_output=False, agent_id=agent_id)


def test_an_agent_run_is_recorded(u):
    _ns("acme")
    agent_id, run_id = _agent_run()
    client = MagicMock()
    client.messages.create.return_value = _response(tin=300, tout=40)
    assert _execute(client, run_id, agent_id)["status"] == "done"
    (row,) = _rows(source="agent")
    assert (row["namespace"], row["agent"], row["run_id"], row["tokens_in"], row["tokens_out"]) == ("acme", "briefing-agent", run_id, 300, 40)


def test_every_step_of_a_tool_loop_is_recorded_not_only_the_last(u):
    from agents import executor
    tool_use = SimpleNamespace(type="tool_use", id="t1", name="noop", input={})
    first = SimpleNamespace(model=SONNET, stop_reason="tool_use", content=[tool_use],
                            usage=SimpleNamespace(input_tokens=100, output_tokens=10, cache_read_input_tokens=0, cache_creation_input_tokens=0))
    client = MagicMock()
    client.messages.create.side_effect = [first, _response(tin=200, tout=20)]
    with patch("core.tools.call_tool", return_value="ok"):
        executor._run_with_tools(client, SONNET, 100, 0.5, [], [{"role": "user", "content": "x"}], [{"name": "noop"}],
                                 namespace="acme", agent_name="a", run_id="r9")
    rows = _rows(source="tool")
    assert sorted(r["tokens_in"] for r in rows) == [100, 200] and {r["run_id"] for r in rows} == {"r9"}


def test_a_stream_is_recorded(u):
    from agents import executor

    class Stream:
        text_stream = iter(["a", "b"])

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get_final_message(self):
            return _response(tin=70, tout=7)
    client = MagicMock()
    client.messages.stream.return_value = Stream()
    with patch.object(executor, "_get_client", return_value=client):
        chunks = list(executor.execute_stream("briefing-agent", "s", "hi", "acme", SONNET, 100, 0.5, {}))
    assert chunks[-1]["_done"] is True
    (row,) = _rows(source="stream")
    assert (row["namespace"], row["tokens_in"], row["tokens_out"]) == ("acme", 70, 7)


def test_the_eval_consolidation_and_cortex_calls_are_recorded(u):
    from agents import evaluator
    from cortex import brain
    _ns("acme")
    agent_id, run_id = _agent_run()
    client = MagicMock()
    client.messages.create.return_value = _response(model=HAIKU, tin=50, tout=5,
                                                    text='{"task_completion":4,"factual_grounding":4,"conciseness":4,"safety":1,"reasoning":"ok"}')
    with patch("agents.executor._get_client", return_value=client):
        evaluator._do_evaluate(run_id, "p", "out", "")
        brain._explain("acme", [{"severity": "high", "kind": "x", "key": "k", "title": "t", "detail": "d", "namespace": "acme"}])
    assert _rows(source="eval")[0]["namespace"] == "acme"          # found through the run it judged
    assert _rows(source="cortex")[0]["namespace"] == "acme"

    from memory import consolidator
    entries = [{"id": f"e{i}", "key": f"k{i}", "value": f"v{i}"} for i in range(3)]
    with patch("agents.executor._get_client", return_value=client), patch("memory.engine.write", return_value={"id": "n"}), \
            patch("core.database.get_db"):
        try:
            consolidator._consolidate_cluster("acme", "facts", entries, {"consolidated": 0})
        except Exception:
            pass
    assert _rows(source="consolidation")[0]["namespace"] == "acme"


# ---- limits ----------------------------------------------------------------------------------------------------------

def test_no_limit_means_no_state_and_no_block(u):
    u.setenv("USAGE_BUDGET_ENFORCE", "true")
    _rec()
    assert usage.status("acme")["state"] == "none" and usage.blocked("acme") == ""
    assert usage.status("acme")["limit_usd"] is None and usage.status("acme")["pct"] is None


def test_status_states_follow_the_percentage(u):
    _ns("acme")
    usage.set_budget("acme", 10, "ann")
    assert usage.status("acme")["state"] == "ok"
    _rec(cost_tokens=4_000_000)                         # $8 of $10
    assert usage.status("acme")["state"] == "warn" and usage.status("acme")["pct"] == 80
    _rec(cost_tokens=1_000_000)                         # $10 of $10
    assert usage.status("acme")["state"] == "limit"


def test_a_limit_never_stops_anything_while_enforcement_is_off(u):
    _ns("acme")
    usage.set_budget("acme", 1, "ann")
    _rec(cost_tokens=5_000_000)
    assert usage.status("acme")["state"] == "limit" and usage.blocked("acme") == ""
    usage.check("acme")                                  # no raise


def test_enforcement_blocks_the_client_at_its_limit_only(u):
    u.setenv("USAGE_BUDGET_ENFORCE", "true")
    _ns("acme"), _ns("other")
    usage.set_budget("acme", 1, "ann")
    _rec("acme", cost_tokens=1_000_000)
    with pytest.raises(usage.BudgetExceeded) as err:
        usage.check("acme")
    assert "$" not in str(err.value)                    # no amounts shown to whoever hits it
    usage.check("other")                                # another client is unaffected


def test_the_system_wide_limit_blocks_everyone(u):
    u.setenv("USAGE_BUDGET_ENFORCE", "true")
    _ns("acme"), _ns("other")
    usage.set_budget("*", 1, "ann")
    _rec("other", cost_tokens=1_000_000)
    with pytest.raises(usage.BudgetExceeded):
        usage.check("acme")


def test_last_months_spend_does_not_count(u):
    _ns("acme")
    usage.set_budget("acme", 1, "ann")
    with get_db() as conn:
        conn.execute("INSERT INTO llm_usage (id, ts, namespace, model, cost_usd) VALUES ('old', '2020-01-15T00:00:00Z', 'acme', ?, 99)", (SONNET,))
    assert usage.status("acme")["spent_usd"] == 0 and usage.status("acme")["state"] == "ok"


def test_a_broken_meter_lets_the_call_through(u):
    u.setenv("USAGE_BUDGET_ENFORCE", "true")
    with patch("core.usage.limits", side_effect=RuntimeError("db gone")):
        assert usage.blocked("acme") == ""
        usage.check("acme")


def test_a_run_at_its_limit_fails_before_any_model_call_and_says_why(u):
    u.setenv("USAGE_BUDGET_ENFORCE", "true")
    _ns("acme")
    usage.set_budget("acme", 1, "ann")
    _rec("acme", cost_tokens=1_000_000)
    agent_id, run_id = _agent_run()
    client = MagicMock()
    result = _execute(client, run_id, agent_id)
    assert result["status"] == "failed" and "spending limit" in result["error"]
    client.messages.create.assert_not_called()
    from agents.dispatcher import get_run
    assert get_run(run_id)["status"] == "failed"


def test_a_stream_at_its_limit_stops_before_any_model_call(u):
    from agents import executor
    u.setenv("USAGE_BUDGET_ENFORCE", "true")
    usage.set_budget("*", 1, "ann")
    _rec("acme", cost_tokens=1_000_000)
    client = MagicMock()
    with patch.object(executor, "_get_client", return_value=client), pytest.raises(usage.BudgetExceeded):
        list(executor.execute_stream("briefing-agent", "s", "hi", "acme", SONNET, 100, 0.5, {}))
    client.messages.stream.assert_not_called()


def test_eval_consolidation_and_cortex_skip_quietly_at_the_limit(u):
    from agents import evaluator
    from cortex import brain
    u.setenv("USAGE_BUDGET_ENFORCE", "true")
    _ns("acme")
    usage.set_budget("acme", 1, "ann")
    _rec("acme", cost_tokens=1_000_000)
    agent_id, run_id = _agent_run()
    client = MagicMock()
    with patch("agents.executor._get_client", return_value=client):
        evaluator._do_evaluate(run_id, "p", "out", "")
        assert brain._explain("acme", [{"severity": "high", "kind": "x", "key": "k", "title": "t", "detail": "d"}]) == ({}, 0, 0)
    client.messages.create.assert_not_called()


# ---- budgets: validation and audit -----------------------------------------------------------------------------------

def test_set_budget_validates(u):
    _ns("acme")
    for bad in (0, -5, True, "50", 2_000_000, float("nan")):
        with pytest.raises(ValueError):
            usage.set_budget("acme", bad, "ann")
    with pytest.raises(ValueError):
        usage.set_budget("no-such-client", 5, "ann")
    assert usage.limits() == {}


def test_set_budget_updates_removes_and_is_audited(u):
    _ns("acme")
    usage.set_budget("acme", 5, "ann")
    usage.set_budget("acme", 9, "ann")
    assert usage.limits() == {"acme": 9.0}
    usage.set_budget("acme", None, "ann")
    assert usage.limits() == {}
    with get_db() as conn:
        events = conn.execute("SELECT COUNT(*) AS c FROM auth_events WHERE event_type='usage_budget_set'").fetchone()["c"]
    assert events == 3


# ---- alerts ----------------------------------------------------------------------------------------------------------

def test_alerts_are_off_by_default(u, mail):
    u.setenv("NOTIFY_EMAIL", "owner@example.com")
    _ns("acme")
    usage.set_budget("acme", 1, "ann")
    _rec(cost_tokens=1_000_000)
    assert mail == []


def test_one_warning_and_one_limit_mail_each_once(u, mail):
    u.setenv("USAGE_ALERTS", "true")
    u.setenv("NOTIFY_EMAIL", "owner@example.com")
    _ns("acme")
    usage.set_budget("acme", 10, "ann")
    _rec(cost_tokens=4_000_000)                         # 80%
    usage._last_alert_check.clear()
    _rec(cost_tokens=1)                                 # still warn: no second mail
    assert len(mail) == 1 and "80%" in mail[0][1] and mail[0][0] == "owner@example.com"
    usage._last_alert_check.clear()
    _rec(cost_tokens=1_000_000)                         # 100%
    usage._last_alert_check.clear()
    _rec(cost_tokens=1)
    assert len(mail) == 2 and "limit reached" in mail[1][1]


def test_the_limit_mail_says_whether_anything_was_paused(u, mail):
    u.setenv("USAGE_ALERTS", "true")
    u.setenv("NOTIFY_EMAIL", "owner@example.com")
    _ns("acme")
    usage.set_budget("acme", 1, "ann")
    _rec(cost_tokens=1_000_000)
    assert "not being enforced" in mail[0][2]


def test_no_recipient_means_nothing_is_claimed_or_sent(u, mail):
    u.setenv("USAGE_ALERTS", "true")
    _ns("acme")
    usage.set_budget("acme", 1, "ann")
    _rec(cost_tokens=1_000_000)
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) AS c FROM usage_alerts").fetchone()["c"] == 0
    assert mail == []


def test_a_mail_failure_or_exception_never_costs_a_call(u, mail):
    u.setenv("USAGE_ALERTS", "true")
    u.setenv("NOTIFY_EMAIL", "owner@example.com")
    _ns("acme")
    usage.set_budget("acme", 1, "ann")
    mail.ok = False
    _rec(cost_tokens=1_000_000)                         # send fails: the row is still written
    assert len(_rows()) == 1
    with patch("core.usage._check_limit_alert", side_effect=RuntimeError("boom")):
        usage._last_alert_check.clear()
        _rec(cost_tokens=1)
    assert len(_rows()) == 2


def test_alert_mail_carries_amounts_and_the_client_name_only(u, mail):
    u.setenv("USAGE_ALERTS", "true")
    u.setenv("NOTIFY_EMAIL", "owner@example.com")
    _ns("acme")
    usage.set_budget("acme", 1, "ann")
    _rec(cost_tokens=1_000_000, agent="<script>secret-agent-name</script>", run_id="run-with-secret")
    body = mail[0][2]
    assert "acme" in body and "$2.00" in body and "secret" not in body


def test_a_client_name_is_escaped_in_the_mail(u, mail):
    u.setenv("USAGE_ALERTS", "true")
    u.setenv("NOTIFY_EMAIL", "owner@example.com")
    _ns("x<i>y")
    usage.set_budget("x<i>y", 1, "ann")
    _rec("x<i>y", cost_tokens=1_000_000)
    assert "<i>" not in mail[0][2] and "x&lt;i&gt;y" in mail[0][2]


def _history(ns, days, per_day):
    with get_db() as conn:
        for d in range(1, days + 1):
            conn.execute("INSERT INTO llm_usage (id, ts, namespace, model, cost_usd) VALUES (?, strftime('%Y-%m-%dT12:00:00Z','now', ?), ?, ?, ?)",
                         (f"h{ns}{d}", f"-{d} days", ns, SONNET, per_day))


def test_a_spike_against_the_recent_norm_sends_one_mail(u, mail):
    u.setenv("USAGE_ALERTS", "true")
    u.setenv("NOTIFY_EMAIL", "owner@example.com")
    _ns("acme")
    _history("acme", 5, 1.0)                            # normal: about $0.71 a day over 7 days
    _rec(cost_tokens=2_000_000)                         # $4 today
    usage._last_alert_check.clear()
    _rec(cost_tokens=10)
    spikes = [m for m in mail if "Unusual" in m[1]]
    assert len(spikes) == 1 and "client acme" in spikes[0][1]       # not a second mail for the whole system


def test_no_spike_without_enough_history_or_below_the_floor(u, mail):
    u.setenv("USAGE_ALERTS", "true")
    u.setenv("NOTIFY_EMAIL", "owner@example.com")
    _ns("new"), _ns("small")
    _rec("new", cost_tokens=5_000_000)                  # a new client: no normal yet
    _history("small", 5, 0.01)
    usage._last_alert_check.clear()
    usage.record(namespace="small", source="agent", model=SONNET, tokens_in=100_000)          # $0.20: 20x normal, under the $1 floor
    assert not [m for m in mail if "client new" in m[1] or "client small" in m[1]]


# ---- the API ---------------------------------------------------------------------------------------------------------

def _login(client, name, role, ns=None):
    create_user(name, "Passw0rd!x", role=role, namespace=ns)
    r = client.post("/api/v1/auth/login", json={"username": name, "password": "Passw0rd!x"})
    return {"Authorization": f"Bearer {r.json['access_token']}"}


def test_summary_splits_the_spend_and_scopes_a_client_to_their_own(client, u):
    _ns("acme"), _ns("other")
    _rec("acme", cost_tokens=1_000_000, agent="a1")
    _rec("other", cost_tokens=3_000_000, model=HAIKU, source="eval")
    admin = _login(client, "root", "admin")
    body = client.get("/api/v1/usage/summary", headers=admin).json
    assert body["total"]["calls"] == 2 and {r["namespace"] for r in body["by_namespace"]} == {"acme", "other"}
    assert {r["model"] for r in body["by_model"]} == {SONNET, HAIKU} and len(body["by_day"]) == 1
    mine = client.get("/api/v1/usage/summary?namespace=other", headers=_login(client, "cora", "client", "acme")).json
    assert mine["total"]["calls"] == 1 and "by_namespace" not in mine and mine["namespace"] == "acme"
    assert client.get("/api/v1/usage/summary?days=x", headers=admin).status_code == 400


def test_unauthenticated_and_wrong_roles_are_refused(client, u):
    _ns("acme")
    assert client.get("/api/v1/usage/summary").status_code == 401
    assert client.get("/api/v1/usage/budgets").status_code == 401
    cora = _login(client, "cora", "client", "acme")
    assert client.get("/api/v1/usage/budgets", headers=cora).status_code == 403
    assert client.put("/api/v1/usage/budgets/acme", json={"monthly_usd": 5}, headers=cora).status_code == 403
    op = _login(client, "oli", "operator")
    assert client.get("/api/v1/usage/budgets", headers=op).status_code == 200
    assert client.put("/api/v1/usage/budgets/acme", json={"monthly_usd": 5}, headers=op).status_code == 403


def test_budgets_can_be_set_listed_and_removed_by_an_admin(client, u):
    _ns("acme")
    admin = _login(client, "root", "admin")
    assert client.put("/api/v1/usage/budgets/acme", json={"monthly_usd": 20}, headers=admin).status_code == 200
    assert client.put("/api/v1/usage/budgets/*", json={"monthly_usd": 100}, headers=admin).status_code == 200
    _rec("acme", cost_tokens=5_000_000)                 # $10
    body = client.get("/api/v1/usage/budgets", headers=admin).json
    assert body["system"]["limit_usd"] == 100 and body["settings"]["enforce"] is False
    assert body["clients"][0]["namespace"] == "acme" and body["clients"][0]["pct"] == 50
    assert client.put("/api/v1/usage/budgets/acme", json={"monthly_usd": None}, headers=admin).status_code == 200
    assert usage.limits() == {"*": 100.0}


def test_bad_budget_requests_are_refused(client, u):
    _ns("acme")
    admin = _login(client, "root", "admin")
    for body in ({}, {"monthly_usd": -1}, {"monthly_usd": "ten"}, {"monthly_usd": 0}):
        assert client.put("/api/v1/usage/budgets/acme", json=body, headers=admin).status_code == 400
    assert client.put("/api/v1/usage/budgets/ghost", json={"monthly_usd": 5}, headers=admin).status_code == 400
    assert usage.limits() == {}


# ---- guards ----------------------------------------------------------------------------------------------------------

def test_the_usage_module_never_stores_prompts_or_answers():
    code = (ROOT / "core" / "usage.py").read_text(encoding="utf-8")
    for word in ("prompt", "content", "output_text"):
        assert word not in code.split('"""', 2)[2].replace("USAGE_", ""), word


def test_every_model_call_site_is_metered():
    """A new messages.create / messages.stream call must record usage, so a call can never be missed from the bill."""
    import re
    missing = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if {"tests", "venv", ".venv", "dist", "scripts"} & set(rel.parts):
            continue
        text = path.read_text(encoding="utf-8")
        calls = len(re.findall(r"\.messages\.(?:create|stream)\(", text))
        if calls and text.count("record_response(") < calls:
            missing.append(f"{rel}: {calls} model calls, {text.count('record_response(')} recorded")
    assert not missing, missing


# ---- the Spend and Limits tab ----------------------------------------------------------------------------------------

def _spend_page():
    import streamlit as st
    from dashboard._pages import _observability

    answers = st.session_state.get("_a")
    posted = st.session_state.setdefault("_posted", [])

    def api_get(path, timeout=3):
        return answers.get(path.split("?")[0]) if isinstance(answers, dict) else answers

    def api_post(path, data=None, timeout=5, method="POST"):
        posted.append((path, data, method))
        return {"ok": True}
    _observability._render_spend(api_get, api_post, st.session_state.get("_role", "admin"))


BUDGETS = {"settings": {"ledger": True, "enforce": False, "alerts": False, "warn_pct": 80},
           "system": {"namespace": "*", "limit_usd": 100.0, "spent_usd": 12.5, "pct": 12.5, "state": "ok"},
           "clients": [{"namespace": "<b>acme</b>", "limit_usd": 10.0, "spent_usd": 9.0, "pct": 90.0, "state": "warn"},
                       {"namespace": "free", "limit_usd": None, "spent_usd": 1.0, "pct": None, "state": "none"}]}
SUMMARY = {"days": 30, "total": {"calls": 4, "tokens_in": 100, "tokens_out": 50, "cost_usd": 12.5},
           "by_day": [{"day": "2026-12-04", "calls": 4, "tokens_in": 1, "tokens_out": 1, "cost_usd": 12.5}],
           "by_model": [{"model": SONNET, "calls": 4, "tokens_in": 1, "tokens_out": 1, "cost_usd": 12.5}], "by_source": [], "by_namespace": [], "by_agent": []}


def _run(answers, role="admin"):
    pytest.importorskip("streamlit.testing.v1")
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_function(_spend_page, default_timeout=20)
    at.session_state["_a"] = answers
    at.session_state["_role"] = role
    return at.run()


def test_the_tab_shows_bars_and_says_limits_are_not_enforced():
    at = _run({"/usage/budgets": BUDGETS, "/usage/summary": SUMMARY})
    assert not at.exception
    assert len(at.get("progress")) == 2                  # the system and the one client with a limit
    assert any("not enforced" in c.value for c in at.caption)
    assert any("free: $1.00 this month, no limit set" in t.value for t in at.text)


def test_the_tab_survives_a_failed_or_odd_answer():
    assert not _run(None).exception
    assert not _run({"/usage/budgets": {"nonsense": 1}, "/usage/summary": {}}).exception
    assert not _run({"/usage/budgets": {**BUDGETS, "clients": None}, "/usage/summary": {**SUMMARY, "total": None, "by_day": None}}).exception


def test_only_an_admin_gets_the_limit_form():
    assert len(_run({"/usage/budgets": BUDGETS, "/usage/summary": SUMMARY}, role="admin").button) == 1
    assert len(_run({"/usage/budgets": BUDGETS, "/usage/summary": SUMMARY}, role="operator").button) == 0
