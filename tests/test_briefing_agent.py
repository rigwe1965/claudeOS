"""Briefing agent: global (no country or industry assumed), the install's git history stays private to the
workspaces allowed to see it, and a briefing does not report itself."""
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from core import tools
from core.tools import system_tools as st

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def db(monkeypatch):
    from core import database
    from scripts.migrate import MIGRATIONS_DIR

    with sqlite3.connect(":memory:") as conn:
        conn.row_factory = sqlite3.Row
        monkeypatch.setattr(database, "_get_connection", lambda: conn)
        for migration in sorted(MIGRATIONS_DIR.glob("*.sql")):
            database.run_migration(migration)
        conn.execute("INSERT INTO agents (id, name, display_name, system_prompt) VALUES ('a1','analysis-agent','Analysis Agent','x')")
        yield conn


def _run(conn, rid, ns, status, error=None, tin=100, tout=50):
    conn.execute(
        "INSERT INTO agent_runs (id, agent_id, namespace, input, status, tokens_in, tokens_out, error, created_at) "
        "VALUES (?, 'a1', ?, '{\"prompt\": \"do a thing\"}', ?, ?, ?, ?, datetime('now'))",
        (rid, ns, status, tin, tout, error))


def _settings(monkeypatch, value):
    monkeypatch.setattr("core.config.get_settings", lambda: SimpleNamespace(GIT_LOG_NAMESPACES=value))


def test_git_history_is_hidden_from_other_workspaces(monkeypatch):
    _settings(monkeypatch, "global")
    monkeypatch.setattr(st, "_get_git_log", lambda **kw: "SECRET COMMITS")
    out = st.call_tool("get_git_log", {}, namespace="acme-corp")
    assert "SECRET COMMITS" not in out and "not shared" in out


def test_git_history_is_available_to_allowed_workspaces(monkeypatch):
    _settings(monkeypatch, "global, ops-team")
    monkeypatch.setattr(st, "_get_git_log", lambda **kw: "COMMITS")
    assert st.call_tool("get_git_log", {}, namespace="ops-team") == "COMMITS"
    assert st.call_tool("get_git_log", {}, namespace="global") == "COMMITS"


def test_empty_setting_hides_git_history_everywhere(monkeypatch):
    _settings(monkeypatch, "")
    assert "not shared" in st.call_tool("get_git_log", {}, namespace="global")


def test_git_log_does_not_collect_author_names(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return SimpleNamespace(stdout="abc1234|2026-12-03 10:00:00 +0100|Fix the thing")

    monkeypatch.setattr("subprocess.run", fake_run)
    out = st._get_git_log(24, 5)
    assert "%an" not in " ".join(seen["cmd"]) and "by " not in out and "Fix the thing" in out


def test_run_log_summarises_and_leaves_the_asking_run_out(db):
    _run(db, "r1", "ns", "completed")
    _run(db, "r2", "ns", "failed", error="boom")
    _run(db, "me", "ns", "running")
    out = st.call_tool("get_agent_runs", {"_exclude_run_id": "me"}, namespace="ns")
    assert "2 found" in out and "Summary:" in out and "1 failed" in out and "Analysis Agent x2" in out
    assert "running" not in out.split("Summary:")[1].split("\n")[0]


def test_run_log_is_scoped_to_the_workspace(db):
    _run(db, "r1", "ns-a", "completed")
    assert "No agent runs found" in st.call_tool("get_agent_runs", {}, namespace="ns-b")


def test_core_tools_pass_the_callers_run_id_to_the_run_log(monkeypatch):
    got = {}
    monkeypatch.setattr(tools, "_sys_call", lambda name, inp, ns: got.update(inp) or "ok")
    tools.call_tool("get_agent_runs", {"hours": 24}, namespace="ns", context={"run_id": "R9"})
    assert got["_exclude_run_id"] == "R9"


def test_briefing_prompt_assumes_no_country_and_has_the_new_rules():
    d = yaml.safe_load((ROOT / "agents" / "definitions" / "briefing-agent.yaml").read_text(encoding="utf-8"))
    text = d["system_prompt"]
    for banned in ("Nigeria", "Nigerian", "WAT", "Lagos"):
        assert banned not in text
    for needed in ("The request wins", "workspace profile", "UTC", "Untrusted content", "SEARCH SERVICE ERROR", "Never list every run"):
        assert needed in text
    assert d["max_tokens"] >= 4096
