"""Client manager agent: reads the whole workspace memory through list_memory (never another workspace's),
and its prompt carries no personal name."""
import sqlite3
from pathlib import Path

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
        yield conn


def _mem(ns, key, value, category="fact"):
    from memory import store
    from memory.schemas import MemoryEntryCreate
    store.write(MemoryEntryCreate(namespace=ns, category=category, key=key, value=value, source="user"))


def test_list_memory_returns_every_entry_of_the_workspace(db):
    for i in range(15):
        _mem("ns-a", f"project_{i:02d}", f"Project {i}: on track")
    out = st.call_tool("list_memory", {}, namespace="ns-a")
    assert "15 of 15 entries" in out
    assert all(f"project_{i:02d}" in out for i in range(15))


def test_list_memory_never_shows_other_workspaces_or_global(db):
    _mem("ns-a", "mine", "visible")
    _mem("ns-b", "theirs", "SECRET OTHER CLIENT")
    _mem("global", "owner", "SECRET GLOBAL")
    out = st.call_tool("list_memory", {}, namespace="ns-a")
    assert "visible" in out and "SECRET" not in out


def test_list_memory_filters_and_reports_when_more_exist(db):
    for i in range(6):
        _mem("ns-a", f"k{i}", "alpha" if i < 3 else "beta")
    assert "3 of 3" in st.call_tool("list_memory", {"query": "alpha"}, namespace="ns-a")
    out = st.call_tool("list_memory", {"limit": 2}, namespace="ns-a")
    assert "2 of 6" in out and "narrow with category or query" in out


def test_list_memory_empty_workspace_and_category_filter(db):
    assert "No memory entries found" in st.call_tool("list_memory", {}, namespace="ns-a")
    _mem("ns-a", "d1", "chose X", category="decision")
    _mem("ns-a", "f1", "a fact")
    out = st.call_tool("list_memory", {"category": "decision"}, namespace="ns-a")
    assert "d1" in out and "f1" not in out


def test_list_memory_hides_the_agents_own_activity_logs(db):
    _mem("ns-a", "project_x", "real client fact")
    _mem("ns-a", "activity_log:client-manager-agent:202612031200", "[ACTIVITY] earlier card output", category="context")
    out = st.call_tool("list_memory", {}, namespace="ns-a")
    assert "1 of 1" in out and "real client fact" in out and "ACTIVITY" not in out


def test_long_values_are_cut_and_output_is_labelled_as_data(db, monkeypatch):
    _mem("ns-a", "long", "x" * 2000)
    raw = st.call_tool("list_memory", {}, namespace="ns-a")
    assert "...[cut]" in raw and len(raw) < 1000
    out = tools.call_tool("list_memory", {}, namespace="ns-a")
    assert out.startswith("[Result of tool 'list_memory'.") and out.rstrip().endswith("[End of tool data]")


def test_prompt_has_no_personal_name_and_uses_the_tool():
    d = yaml.safe_load((ROOT / "agents" / "definitions" / "client-manager-agent.yaml").read_text(encoding="utf-8"))
    assert "Rigwe" not in d["system_prompt"]
    assert d["tools"] == ["list_memory"]
    for needed in ("Call `list_memory` first", "OVERDUE", "DATA CHECKS", "Untrusted content", "workspace id"):
        assert needed in d["system_prompt"]
    assert d["max_tokens"] >= 4096


def test_list_memory_details_show_ids_and_expired_entries(db):
    from datetime import datetime, timedelta, timezone
    from memory import store
    from memory.schemas import MemoryEntryCreate
    live = store.write(MemoryEntryCreate(namespace="ns-a", category="fact", key="k1", value="v1", source="user", confidence=0.85))
    gone = store.write(MemoryEntryCreate(namespace="ns-a", category="reminder", key="r1", value="old reminder", source="user",
                                         expires_at=datetime.now(timezone.utc) - timedelta(days=3)))
    plain = st.call_tool("list_memory", {}, namespace="ns-a")
    assert "id=" not in plain and "r1" not in plain  # normal mode: no ids, expired entries hidden
    detail = st.call_tool("list_memory", {"details": True}, namespace="ns-a")
    assert f"id={live.id}" in detail and f"id={gone.id}" in detail and "confidence=0.85" in detail and "expires=never" in detail


def test_list_memory_pages_with_offset(db):
    for i in range(7):
        _mem("ns-a", f"k{i}", f"value {i}")
    first = st.call_tool("list_memory", {"limit": 3}, namespace="ns-a")
    assert "3 of 7" in first and "offset=3" in first
    second = st.call_tool("list_memory", {"limit": 3, "offset": 3}, namespace="ns-a")
    assert "entries 4-6 of 7" in second and "offset=6" in second
    last = st.call_tool("list_memory", {"limit": 3, "offset": 6}, namespace="ns-a")
    assert "entries 7-7 of 7" in last and "more:" not in last
    assert "No more entries" in st.call_tool("list_memory", {"offset": 50}, namespace="ns-a")
    assert all(f"k{i}" in first + second + last for i in range(7))
