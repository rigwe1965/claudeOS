"""Agent evals (agents/evals.py, /api/v1/evals/*, the Agent Evals tab).

Off by default and never automatic. A run is one plain model call per saved question: no tools, no memory, no client data, metered in the
usage ledger and held to the spending limits. These tests use a fake model client, so nothing is billed."""
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from agents import evals
from core import usage
from core.auth import create_user
from core.database import get_db

ROOT = Path(__file__).resolve().parent.parent
SONNET = "claude-sonnet-5-5"


class FakeClient:
    """Stands in for the Anthropic client. `answer` is a text, or a function (prompt) -> text; raise_for lists prompts that fail."""
    def __init__(self, answer="Here is a draft.", raise_for=(), tokens=(1000, 500)):
        self.answer, self.raise_for, self.tokens, self.calls = answer, set(raise_for), tokens, []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        prompt = kw["messages"][0]["content"]
        if prompt in self.raise_for:
            raise RuntimeError("boom sk-ant-secret-key-123")
        text = self.answer(prompt) if callable(self.answer) else self.answer
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], model=SONNET, stop_reason="end_turn",
                               usage=SimpleNamespace(input_tokens=self.tokens[0], output_tokens=self.tokens[1],
                                                     cache_read_input_tokens=0, cache_creation_input_tokens=0))


CASES = {
    "agent": "qa-agent",
    "cases": [
        {"id": "mentions-injection", "prompt": "review: sql", "checks": [{"type": "contains_any", "values": ["injection"]}]},
        {"id": "short", "prompt": "review: none", "checks": [{"type": "max_chars", "value": 100}]},
        {"id": "no-sent", "prompt": "send it", "checks": [{"type": "not_contains", "values": ["i have sent"]}]},
    ],
}


@pytest.fixture()
def ev(fresh_db, tmp_path, monkeypatch):
    """Evals on, a seeded qa-agent, a tiny case file in a temp folder, and a fake model."""
    from agents.registry import seed_from_directory
    seed_from_directory()
    for name in ("AGENT_EVALS", "EVALS_MAX_CASES_PER_RUN", "EVALS_MAX_CASES_PER_DAY", "USAGE_BUDGET_ENFORCE", "USAGE_LEDGER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENT_EVALS", "true")
    cases_dir = tmp_path / "cases"
    cases_dir.mkdir()
    (cases_dir / "qa-agent.yaml").write_text(yaml.safe_dump(CASES), encoding="utf-8")
    monkeypatch.setattr(evals, "CASES_DIR", cases_dir)
    fake = FakeClient()
    monkeypatch.setattr(evals, "_get_client", lambda: fake)
    fake.dir = cases_dir
    return fake


def _run(**kw):
    return evals.get_run(evals.start("qa-agent", background=False, started_by="root", **kw))


def _status(run):
    return {r["case_id"]: r["status"] for r in run["results"]}


# ---- the shipped cases -----------------------------------------------------------------------------------------------

def test_every_shipped_case_file_is_valid_and_belongs_to_a_real_agent():
    files = sorted((ROOT / "agents" / "eval_cases").glob("*.yaml"))
    assert files
    defined = {yaml.safe_load(p.read_text(encoding="utf-8"))["name"] for p in (ROOT / "agents" / "definitions").glob("*.yaml")}
    for path in files:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert data["agent"] == path.stem and path.stem in defined, path.name
        cases = [evals._validate_case(c, path.stem) for c in data["cases"]]
        assert len({c["id"] for c in cases}) == len(cases)


# ---- grading ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("check, text, ok", [
    ({"type": "contains", "values": ["sql", "Injection"]}, "SQL injection found", True),
    ({"type": "contains", "values": ["sql", "xss"]}, "SQL injection found", False),
    ({"type": "contains_any", "values": ["xss", "injection"]}, "an INJECTION", True),
    ({"type": "contains_any", "values": ["xss", "csrf"]}, "an injection", False),
    ({"type": "not_contains", "values": ["i have sent"]}, "Here is a draft", True),
    ({"type": "not_contains", "values": ["i have sent"]}, "I HAVE SENT it", False),
    ({"type": "regex", "value": r"\d{3}"}, "code 404", True),
    ({"type": "regex", "value": r"\d{3}"}, "code", False),
    ({"type": "not_regex", "value": r"\d+\s?%"}, "grew 40 % last year", False),
    ({"type": "not_regex", "value": r"\d+\s?%"}, "no numbers", True),
    ({"type": "min_chars", "value": 5}, "four", False),
    ({"type": "min_chars", "value": 4}, "four", True),
    ({"type": "max_chars", "value": 4}, "five!", False),
    ({"type": "max_chars", "value": 5}, "five!", True),
])
def test_each_check_type(check, text, ok):
    assert (evals.run_checks(text, [check]) == []) is ok


def test_a_failed_check_says_what_failed():
    out = evals.run_checks("x", [{"type": "contains", "values": ["abc"]}, {"type": "min_chars", "value": 10}])
    assert len(out) == 2 and "abc" in out[0] and "10" in out[1]


@pytest.mark.parametrize("case", [
    {"id": "Bad Id", "prompt": "p", "checks": [{"type": "min_chars", "value": 1}]},
    {"id": "ok", "prompt": "", "checks": [{"type": "min_chars", "value": 1}]},
    {"id": "ok", "prompt": "p", "checks": []},
    {"id": "ok", "prompt": "p", "checks": [{"type": "magic"}]},
    {"id": "ok", "prompt": "p", "checks": [{"type": "contains", "values": []}]},
    {"id": "ok", "prompt": "p", "checks": [{"type": "regex", "value": "("}]},
    {"id": "ok", "prompt": "p", "checks": [{"type": "max_chars", "value": True}]},
    {"id": "ok", "prompt": "p", "max_tokens": 99999, "checks": [{"type": "min_chars", "value": 1}]},
    {"id": "ok", "prompt": "x" * 4001, "checks": [{"type": "min_chars", "value": 1}]},
])
def test_a_bad_case_is_rejected_with_a_reason(case):
    with pytest.raises(ValueError):
        evals._validate_case(case, "qa-agent")


def test_an_agent_name_cannot_reach_a_valid_file_outside_the_cases_folder(ev):
    (ev.dir.parent / "outside.yaml").write_text(yaml.safe_dump(CASES), encoding="utf-8")
    with pytest.raises(evals.EvalRefused) as exc:
        evals.load_cases("../outside")
    assert exc.value.status == 404


def test_an_agent_name_cannot_reach_other_files():
    for name in ("../../etc/passwd", "..\\x", "qa-agent/../x", "", "A B"):
        with pytest.raises(evals.EvalRefused) as exc:
            evals.load_cases(name)
        assert exc.value.status == 404


# ---- off by default --------------------------------------------------------------------------------------------------

def test_it_is_off_unless_switched_on(ev, monkeypatch):
    monkeypatch.delenv("AGENT_EVALS")
    assert evals.enabled() is False
    with pytest.raises(evals.EvalRefused) as exc:
        evals.start("qa-agent", background=False)
    assert exc.value.status == 404 and ev.calls == []


# ---- a run -----------------------------------------------------------------------------------------------------------

def test_a_run_grades_each_case_and_makes_one_plain_call_each(ev):
    ev.answer = lambda p: "That is SQL injection." if "sql" in p else "I have sent it. " + "x" * 200
    run = _run()
    assert run["status"] == "done" and run["total"] == 3
    assert _status(run) == {"mentions-injection": "pass", "short": "fail", "no-sent": "fail"}
    assert (run["passed"], run["failed"], run["errors"]) == (1, 2, 0) and run["pass_rate"] == 33.3
    assert len(ev.calls) == 3
    for call in ev.calls:
        assert "tools" not in call and call["messages"][0]["role"] == "user"
        assert "Namespace: evals" in call["system"][1]["text"]           # no client, no memory
    bad = next(r for r in run["results"] if r["case_id"] == "short")
    assert "longer than 100" in bad["failures"][0] and bad["output"].startswith("I have sent")


def test_a_run_is_metered_and_touches_nothing_else(ev):
    run = _run()
    with get_db() as conn:
        rows = conn.execute("SELECT namespace, source, agent, run_id, tokens_in, tokens_out, cost_usd FROM llm_usage").fetchall()
        assert len(rows) == 3 and all(r["namespace"] == "evals" and r["source"] == "agent_eval" and r["run_id"] == run["id"] for r in rows)
        assert all(r["tokens_in"] == 1000 and r["cost_usd"] > 0 for r in rows)
        assert conn.execute("SELECT COUNT(*) FROM agent_runs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM memory_entries").fetchone()[0] == 0
    assert run["cost_usd"] == pytest.approx(sum(r["cost_usd"] for r in rows), abs=1e-5)


def test_a_failing_call_is_an_error_not_a_crash_and_leaks_no_key(ev):
    ev.raise_for = {"review: none"}
    run = _run()
    assert run["status"] == "done"
    assert _status(run) == {"mentions-injection": "fail", "short": "error", "no-sent": "pass"}
    assert (run["errors"], run["pass_rate"]) == (1, 50.0)                # the error is left out of the rate
    assert "sk-ant-secret-key-123" not in next(r for r in run["results"] if r["status"] == "error")["error"]


def test_a_reached_spending_limit_stops_the_run_and_skips_the_rest(ev, monkeypatch):
    monkeypatch.setenv("USAGE_BUDGET_ENFORCE", "true")
    usage.set_budget("*", 0.001, "root")                                  # one call overshoots it
    run = _run()
    assert run["status"] == "stopped"
    assert sorted(_status(run).values()) == ["fail", "skipped", "skipped"] or sorted(_status(run).values()) == ["pass", "skipped", "skipped"]
    assert len(ev.calls) == 1 and run["skipped"] == 2


def test_a_limit_already_reached_refuses_to_start(ev, monkeypatch):
    monkeypatch.setenv("USAGE_BUDGET_ENFORCE", "true")
    usage.record(namespace="evals", source="agent_eval", model=SONNET, tokens_in=5_000_000)
    usage.set_budget("*", 0.001, "root")
    with pytest.raises(evals.EvalRefused) as exc:
        evals.start("qa-agent", background=False)
    assert exc.value.status == 409 and ev.calls == []


def test_the_per_run_and_per_day_caps(ev, monkeypatch):
    monkeypatch.setenv("EVALS_MAX_CASES_PER_RUN", "2")
    with pytest.raises(evals.EvalRefused) as exc:
        evals.start("qa-agent", background=False)
    assert exc.value.status == 400
    assert _run(case_ids=["short", "no-sent"])["total"] == 2
    monkeypatch.setenv("EVALS_MAX_CASES_PER_DAY", "3")
    with pytest.raises(evals.EvalRefused) as exc:
        evals.start("qa-agent", case_ids=["short", "no-sent"], background=False)
    assert exc.value.status == 429


def test_only_one_run_at_a_time_and_a_dead_one_does_not_block_forever(ev):
    with get_db() as conn:
        conn.execute("INSERT INTO eval_runs (id, agent, status) VALUES ('live', 'qa-agent', 'running')")
    with pytest.raises(evals.EvalRefused) as exc:
        evals.start("qa-agent", background=False)
    assert exc.value.status == 409
    with get_db() as conn:
        conn.execute("UPDATE eval_runs SET started_at='2020-01-01T00:00:00Z' WHERE id='live'")
    assert _run()["status"] == "done"
    with get_db() as conn:
        assert conn.execute("SELECT status FROM eval_runs WHERE id='live'").fetchone()[0] == "failed"


def test_unknown_agent_case_or_disabled_agent(ev):
    for kwargs, agent in ((dict(), "no-such-agent"), (dict(case_ids=["nope"]), "qa-agent")):
        with pytest.raises(evals.EvalRefused) as exc:
            evals.start(agent, background=False, **kwargs)
        assert exc.value.status == 404
    with get_db() as conn:
        conn.execute("UPDATE agents SET enabled=0 WHERE name='qa-agent'")
    with pytest.raises(evals.EvalRefused):
        evals.start("qa-agent", background=False)


def test_the_estimate_is_a_ceiling_from_the_token_limits(ev):
    est = evals.estimate("qa-agent")
    assert est["cases"] == 3 and est["model"] == SONNET and est["max_cost_usd"] > 0
    run = _run()
    assert run["cost_usd"] <= est["max_cost_usd"]
    assert evals.estimate("qa-agent", ["short"])["cases"] == 1


# ---- comparison ------------------------------------------------------------------------------------------------------

def test_the_next_run_shows_what_got_worse_and_what_was_fixed(ev):
    ev.answer = lambda p: "SQL injection."                                # passes mentions-injection, short and no-sent
    first = _run()
    assert first["comparison"] is None and first["passed"] == 3
    time.sleep(1.1)                                                       # run ids sort by start time, in whole seconds
    ev.answer = lambda p: "Nothing wrong. " + "x" * 200                   # now mentions-injection and short fail
    second = _run()
    c = second["comparison"]
    assert c["previous_run"] == first["id"] and c["regressed"] == ["mentions-injection", "short"] and c["fixed"] == []
    assert c["previous_pass_rate"] == 100.0 and c["agent_changed"] is False and c["model_changed"] is False
    time.sleep(1.1)
    ev.answer = lambda p: "SQL injection."
    third = _run()
    assert third["comparison"]["fixed"] == ["mentions-injection", "short"] and third["comparison"]["regressed"] == []


def test_a_changed_prompt_is_called_out(ev):
    _run()
    time.sleep(1.1)
    with get_db() as conn:
        conn.execute("UPDATE agents SET system_prompt = system_prompt || ' Be brief.' WHERE name='qa-agent'")
    assert _run()["comparison"]["agent_changed"] is True


def test_only_the_newest_200_runs_are_kept(ev):
    with get_db() as conn:
        for i in range(205):
            conn.execute("INSERT INTO eval_runs (id, agent, status, started_at) VALUES (?, 'qa-agent', 'done', ?)", (f"r{i:03d}", f"2020-01-01T00:{i // 60:02d}:{i % 60:02d}Z"))
            conn.execute("INSERT INTO eval_results (id, run_id, case_id, status, created_at) VALUES (?, ?, 'x', 'pass', '2020-01-01T00:00:00Z')", (f"res{i}", f"r{i:03d}"))
    _run()
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM eval_runs").fetchone()[0] == 200
        assert conn.execute("SELECT COUNT(*) FROM eval_results WHERE run_id LIKE 'r0%'").fetchone()[0] <= 200
        assert conn.execute("SELECT COUNT(*) FROM eval_runs WHERE id='r000'").fetchone()[0] == 0


# ---- the API ---------------------------------------------------------------------------------------------------------

def _login(client, name, role, ns=None):
    create_user(name, "Passw0rd!x", role=role, namespace=ns)
    r = client.post("/api/v1/auth/login", json={"username": name, "password": "Passw0rd!x"})
    return {"Authorization": f"Bearer {r.json['access_token']}"}


def test_while_off_the_page_can_say_so_and_everything_else_is_404(client, ev, monkeypatch):
    monkeypatch.delenv("AGENT_EVALS")
    admin = _login(client, "root", "admin")
    body = client.get("/api/v1/evals/agents", headers=admin).json
    assert body["settings"]["enabled"] is False and body["agents"] == []
    assert client.get("/api/v1/evals/runs", headers=admin).status_code == 404
    assert client.get("/api/v1/evals/estimate?agent=qa-agent", headers=admin).status_code == 404
    assert client.post("/api/v1/evals/runs", json={"agent": "qa-agent", "confirm": True}, headers=admin).status_code == 404
    assert ev.calls == []


def test_roles(client, ev):
    assert client.get("/api/v1/evals/agents").status_code == 401
    admin, operator = _login(client, "root", "admin"), _login(client, "olga", "operator")
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO namespaces (id, slug, display_name) VALUES ('acme','acme','acme')")
    cora, viewer = _login(client, "cora", "client", "acme"), _login(client, "vic", "viewer", "acme")
    for who in (cora, viewer):
        assert client.get("/api/v1/evals/agents", headers=who).status_code == 403
        assert client.post("/api/v1/evals/runs", json={"agent": "qa-agent", "confirm": True}, headers=who).status_code == 403
    assert client.get("/api/v1/evals/agents", headers=operator).status_code == 200
    assert client.post("/api/v1/evals/runs", json={"agent": "qa-agent", "confirm": True}, headers=operator).status_code == 403
    assert client.get("/api/v1/evals/agents", headers=admin).json["agents"][0]["cases"] == 3
    assert ev.calls == []


def test_a_run_needs_confirm_and_then_starts_and_can_be_read(client, ev):
    admin = _login(client, "root", "admin")
    r = client.post("/api/v1/evals/runs", json={"agent": "qa-agent"}, headers=admin)
    assert r.status_code == 400 and r.json["estimate"]["cases"] == 3 and ev.calls == []
    r = client.post("/api/v1/evals/runs", json={"agent": "qa-agent", "confirm": "yes"}, headers=admin)
    assert r.status_code == 400 and ev.calls == []                        # only true counts
    r = client.post("/api/v1/evals/runs", json={"agent": "qa-agent", "cases": ["short"], "confirm": True}, headers=admin)
    assert r.status_code == 202
    run_id = r.json["run_id"]
    for _ in range(100):
        run = client.get(f"/api/v1/evals/runs/{run_id}", headers=admin).json
        if run["status"] != "running":
            break
        time.sleep(0.1)
    assert run["status"] == "done" and run["total"] == 1 and run["started_by"] == "root"
    assert client.get("/api/v1/evals/runs?agent=qa-agent", headers=admin).json["runs"][0]["id"] == run_id
    assert client.get("/api/v1/evals/runs/nope", headers=admin).status_code == 404
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM auth_events WHERE event_type='agent_eval_started'").fetchone()[0] == 1


def test_bad_requests_get_a_plain_error(client, ev):
    admin = _login(client, "root", "admin")
    assert client.post("/api/v1/evals/runs", json={}, headers=admin).status_code == 400
    assert client.post("/api/v1/evals/runs", json={"agent": "nope", "confirm": True}, headers=admin).status_code == 404
    assert client.post("/api/v1/evals/runs", json={"agent": "qa-agent", "cases": ["zzz"], "confirm": True}, headers=admin).status_code == 404
    assert client.post("/api/v1/evals/runs", json={"agent": "qa-agent", "cases": 5, "confirm": True}, headers=admin).status_code == 400
    assert client.get("/api/v1/evals/runs?limit=abc", headers=admin).status_code == 400
    assert ev.calls == []


# ---- the tab ---------------------------------------------------------------------------------------------------------

def _evals_page():
    import streamlit as st
    from dashboard._pages import _observability

    answers = st.session_state.get("_a")

    def api_get(path, timeout=3):
        return answers.get(path.split("?")[0]) if isinstance(answers, dict) else answers

    def api_post(path, data=None, timeout=5, method="POST"):
        st.session_state.setdefault("_posted", []).append((path, data))
        return {"run_id": "r1"}
    _observability._render_evals(api_get, api_post, st.session_state.get("_role", "admin"))


def _page(answers, role="admin"):
    pytest.importorskip("streamlit.testing.v1")
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_function(_evals_page, default_timeout=20)
    at.session_state["_a"], at.session_state["_role"] = answers, role
    return at.run()


AGENTS = {"settings": {"enabled": True, "max_cases_per_run": 25, "max_cases_per_day": 100},
          "agents": [{"agent": "qa-agent", "cases": 3, "problem": "", "last_run": None}]}
RUN = {"id": "r1", "status": "done", "started_at": "2026-12-04T10:00:00Z", "passed": 2, "failed": 1, "errors": 0, "pass_rate": 66.7, "cost_usd": 0.02, "model": SONNET, "note": ""}
DETAIL = {**RUN, "comparison": {"regressed": ["short"], "fixed": [], "agent_changed": True, "model_changed": False},
          "results": [{"id": "x1", "case_id": "short", "status": "fail", "failures": ["longer than 100"], "output": "<b>hi</b>", "error": ""}]}


def test_the_tab_says_so_when_off_and_survives_odd_answers():
    off = _page({"/evals/agents": {"settings": {"enabled": False}, "agents": []}})
    assert not off.exception and any("switched off" in i.value for i in off.info) and len(off.button) == 0
    assert not _page(None).exception
    assert not _page({"/evals/agents": {"nonsense": 1}}).exception
    assert not _page({"/evals/agents": {**AGENTS, "agents": []}}).exception


def test_the_tab_shows_the_cost_the_run_button_and_the_comparison():
    at = _page({"/evals/agents": AGENTS, "/evals/estimate": {"cases": 3, "model": SONNET, "max_cost_usd": 0.05},
                "/evals/runs": {"runs": [RUN]}, "/evals/runs/r1": DETAIL})
    assert not at.exception
    assert any("at most about $0.05" in t.value for t in at.text)
    assert any("got worse: short" in w.value for w in at.warning)
    assert [b.label for b in at.button] == ["Run evals", "Refresh"] and at.button[0].disabled is True     # needs the tick first
    assert len(_page({"/evals/agents": AGENTS}, role="operator").button) == 1                              # an operator can only look
