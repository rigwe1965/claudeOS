"""Scheduling agent: create_reminder really saves, the reminder job picks it up, refusals are explicit."""
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from core.tools import system_tools as st

ROOT = Path(__file__).resolve().parent.parent
AGENT = yaml.safe_load((ROOT / "agents" / "definitions" / "scheduling-agent.yaml").read_text(encoding="utf-8"))
FLAT = re.sub(r"\s+", " ", AGENT["system_prompt"])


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


def _future(days=2, hour=15):
    d = (datetime.now(timezone.utc) + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return d.strftime("%Y-%m-%dT%H:%M:%S")


def test_prompt_has_no_country_and_requires_saved_confirmation():
    assert AGENT["tools"] == ["create_reminder", "list_memory"]
    for bad in ("WAT", "Nigeria"):
        assert bad not in AGENT["system_prompt"]
    for needed in ('only if the tool says "Saved"', "Never assume a country", "do not save a placeholder",
                   "reminders are one-time and do not repeat", "in_minutes"):
        assert needed in FLAT


def test_create_reminder_saves_in_this_workspace_with_exact_fire_time(db):
    out = st.call_tool("create_reminder", {"action": "Call Anna", "when": _future(), "timezone": "Asia/Tokyo"}, namespace="ns-a")
    assert out.startswith("Saved in workspace 'ns-a'") and "Asia/Tokyo" in out
    row = db.execute("SELECT * FROM memory_entries WHERE category='reminder'").fetchall()
    assert len(row) == 1 and row[0]["namespace"] == "ns-a" and row[0]["notified_at"] is None
    # 15:00 in Tokyo is 06:00 UTC, and the reminder fires exactly then (not an hour later)
    assert row[0]["expires_at"].endswith("06:00:00")


def test_in_minutes_and_default_zone(db):
    out = st.call_tool("create_reminder", {"action": "Send invoice", "in_minutes": 120}, namespace="ns-a")
    assert out.startswith("Saved")
    exp = datetime.strptime(db.execute("SELECT expires_at FROM memory_entries").fetchone()[0], "%Y-%m-%d %H:%M:%S")
    assert abs((exp - datetime.utcnow()).total_seconds() - 7200) < 120


@pytest.mark.parametrize("args, fragment", [
    ({"action": "x", "when": "2020-01-01T09:00:00"}, "in the past"),
    ({"action": "x"}, "exactly one of"),
    ({"action": "x", "when": "tomorrow-ish"}, "not a date"),
    ({"action": "x", "in_minutes": 5, "when": "2030-01-01T00:00:00"}, "exactly one of"),
    ({"action": "", "in_minutes": 5}, "say what"),
    ({"action": "x" * 301, "in_minutes": 5}, "300 characters"),
    ({"action": "x", "when": "2031-01-01T00:00:00", "timezone": "UTC"}, "two years"),
    ({"action": "x", "when": "2026-12-04T15:00:00", "timezone": "Mars/Base"}, "not a known time zone"),
])
def test_refusals_say_not_saved_and_save_nothing(db, args, fragment):
    out = st.call_tool("create_reminder", args, namespace="ns-a")
    assert out.startswith("Not saved") and fragment in out
    assert db.execute("SELECT COUNT(*) FROM memory_entries").fetchone()[0] == 0


def test_reminder_job_sends_what_the_tool_saved(db, monkeypatch):
    from core.config import get_settings
    from notifications import email as mail
    from notifications import reminder_job

    st.call_tool("create_reminder", {"action": "Renew the domain", "in_minutes": 5}, namespace="ns-a")
    db.execute("UPDATE memory_entries SET expires_at = datetime('now', '-1 minutes')")
    s = get_settings()
    for k, v in {"SMTP_HOST": "smtp.example.com", "SMTP_USER": "u", "SMTP_PASSWORD": "p", "NOTIFY_EMAIL": "me@example.com"}.items():
        monkeypatch.setattr(s, k, v)
    sent = MagicMock()
    monkeypatch.setattr(mail, "send_reminder", sent)
    assert reminder_job.run() == 1
    assert "Renew the domain" in sent.call_args.kwargs["subject"]
    assert reminder_job.run() == 0  # marked notified, not sent twice


def test_expire_stale_keeps_unsent_recent_reminders(db):
    from memory import store
    db.execute("INSERT INTO memory_entries (id, namespace, category, key, value, source, expires_at) VALUES "
               "('r1','ns-a','reminder','k1','v','agent', datetime('now','-1 days')),"
               "('r2','ns-a','reminder','k2','v','agent', datetime('now','-40 days')),"
               "('c1','ns-a','context','k3','v','agent', datetime('now','-1 days'))")
    assert store.expire_stale() == 2
    left = [r[0] for r in db.execute("SELECT id FROM memory_entries")]
    assert left == ["r1"]
