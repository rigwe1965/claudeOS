"""The time zone follows the computer (core/tz.py) unless one is pinned, and jobs move when it changes.

Regression: four seeded workflows were pinned to Africa/Lagos (UTC+1 all year), an hour off in a German summer and deaf to SCHEDULER_TIMEZONE."""
import json
from pathlib import Path

import pytest

from core import tz
from core.database import get_db

ROOT = Path(__file__).resolve().parent.parent
SEEDED = ("wf-morning-briefing-001", "wf-memory-curation-001", "wf-client-report-001", "wf-qa-sweep-001")


@pytest.fixture()
def where(monkeypatch):
    """Control where 'this computer' is and what SCHEDULER_TIMEZONE says."""
    state = {"zone": "Europe/Berlin", "cfg": "auto"}
    monkeypatch.setattr("tzlocal.get_localzone_name", lambda: state["zone"])
    monkeypatch.setattr(tz, "configured", lambda: state["cfg"])
    tz._cache.update(at=-1e9, value=None)
    tz._warned.clear()
    yield state
    tz._cache.update(at=-1e9, value=None)


# ---- which zone is in force ------------------------------------------------------------------------------------------

def test_auto_follows_the_computer(where):
    assert tz.effective() == "Europe/Berlin" and tz.describe()["source"] == "detected"
    where["zone"] = "America/New_York"
    assert tz.effective(refresh=True) == "America/New_York"


@pytest.mark.parametrize("raw", ["", "auto", "AUTO", "local", "system"])
def test_every_spelling_of_auto_follows_the_computer(where, raw):
    where["cfg"] = raw
    assert tz.effective() == "Europe/Berlin"


def test_a_pinned_zone_wins_over_the_computer(where):
    where["cfg"], where["zone"] = "Asia/Tokyo", "Europe/Berlin"
    assert tz.effective() == "Asia/Tokyo" and tz.describe()["source"] == "setting"


def test_an_invalid_pin_falls_back_to_the_computer_not_to_a_country(where):
    where["cfg"] = "Mars/Olympus"
    assert tz.effective() == "Europe/Berlin"


def test_an_undetectable_computer_means_utc_never_a_guess(where, monkeypatch):
    def boom():
        raise RuntimeError("no zone")
    monkeypatch.setattr("tzlocal.get_localzone_name", boom)
    assert tz.effective() == "UTC" and tz.describe()["source"] == "fallback"
    where["zone"] = "Not/AZone"
    monkeypatch.setattr("tzlocal.get_localzone_name", lambda: "Not/AZone")
    assert tz.effective(refresh=True) == "UTC"


def test_the_answer_is_cached_for_a_minute_but_refresh_sees_a_move(where):
    assert tz.effective() == "Europe/Berlin"
    where["zone"] = "Asia/Tokyo"
    assert tz.effective() == "Europe/Berlin"              # cached
    assert tz.effective(refresh=True) == "Asia/Tokyo"


def test_the_default_setting_is_auto_not_a_country(monkeypatch):
    import core.config as cfg
    monkeypatch.delenv("SCHEDULER_TIMEZONE", raising=False)
    cfg._settings = None
    try:
        assert cfg.get_settings().SCHEDULER_TIMEZONE == "auto"
    finally:
        cfg._settings = None


def test_resolve_keeps_a_named_zone_and_follows_for_auto_or_nonsense(where):
    assert tz.resolve("Asia/Tokyo") == "Asia/Tokyo"
    for follow in (None, "", "auto", "local", "Nowhere/Land"):
        assert tz.resolve(follow) == "Europe/Berlin"


# ---- the scheduler ---------------------------------------------------------------------------------------------------

def _zone_of(trigger) -> str:
    return str(trigger.timezone)


def test_a_schedule_without_a_zone_follows_the_computer(where):
    from workflows.scheduler import _build_trigger
    spec = {"type": "cron", "day_of_week": "mon-fri", "hour": 7, "minute": 0}
    assert _zone_of(_build_trigger(spec)) == "Europe/Berlin"
    where["zone"] = "America/Chicago"
    tz.effective(refresh=True)
    assert _zone_of(_build_trigger(spec)) == "America/Chicago"


def test_a_schedule_that_names_a_zone_keeps_it_and_auto_follows(where):
    from workflows.scheduler import _build_trigger
    base = {"type": "cron", "hour": 9, "minute": 0}
    assert _zone_of(_build_trigger({**base, "timezone": "Asia/Tokyo"})) == "Asia/Tokyo"
    assert _zone_of(_build_trigger({**base, "timezone": "auto"})) == "Europe/Berlin"
    assert _zone_of(_build_trigger({**base, "timezone": "local"})) == "Europe/Berlin"


@pytest.fixture()
def running(fresh_db, where):
    from workflows import scheduler
    from workflows.registry import seed_from_directory
    scheduler.shutdown_scheduler()                         # an earlier test may have left one running
    seed_from_directory()
    sched = scheduler.init_scheduler()
    yield scheduler, sched
    scheduler.shutdown_scheduler()


def test_the_seeded_workflows_run_in_the_computers_zone(running):
    scheduler, sched = running
    job = sched.get_job("wf_morning-briefing")
    assert job is not None and _zone_of(job.trigger) == "Europe/Berlin"
    assert scheduler._active_tz == "Europe/Berlin"


def test_travelling_moves_every_job_without_a_restart(running, where):
    scheduler, sched = running
    where["zone"] = "America/New_York"
    scheduler._timezone_watch()
    assert scheduler._active_tz == "America/New_York"
    assert _zone_of(sched.get_job("wf_morning-briefing").trigger) == "America/New_York"
    for job_id in ("claudeos_db_backup", "claudeos_db_cleanup", "claudeos_conversation_purge"):      # the clock-time jobs
        job = sched.get_job(job_id)
        assert job is not None and _zone_of(job.trigger) == "America/New_York", job_id
    nxt = sched.get_job("wf_morning-briefing").trigger.get_next_fire_time(None, __import__("datetime").datetime.now(__import__("datetime").timezone.utc))
    assert nxt.hour == 7                                    # still "7:00", now New York's 7:00


def test_nothing_moves_when_the_zone_did_not_change(running, where, monkeypatch):
    scheduler, sched = running
    calls = []
    monkeypatch.setattr(scheduler, "_register_all", lambda s: calls.append(1))
    scheduler._timezone_watch()
    assert calls == []


def test_a_pinned_zone_ignores_where_the_computer_is(running, where):
    scheduler, sched = running
    where["cfg"] = "Asia/Tokyo"
    scheduler._timezone_watch()                            # the pin took effect
    assert scheduler._active_tz == "Asia/Tokyo"
    where["zone"] = "America/New_York"                     # travelling changes nothing now
    scheduler._timezone_watch()
    assert scheduler._active_tz == "Asia/Tokyo"


def test_a_failed_move_keeps_the_jobs_and_never_raises(running, where, monkeypatch):
    scheduler, sched = running
    where["zone"] = "Asia/Tokyo"
    monkeypatch.setattr(scheduler, "_register_all", lambda s: (_ for _ in ()).throw(RuntimeError("boom")))
    scheduler._timezone_watch()                            # must not raise
    assert sched.running and sched.get_job("wf_morning-briefing") is not None


def test_the_watch_job_is_registered(running):
    _, sched = running
    assert sched.get_job("claudeos_timezone_watch") is not None


# ---- the migration ---------------------------------------------------------------------------------------------------

def _spec(wid):
    with get_db() as conn:
        return json.loads(conn.execute("SELECT trigger_spec FROM workflows WHERE id=?", (wid,)).fetchone()["trigger_spec"])


def _put(wid, name, spec):
    with get_db() as conn:
        conn.execute("INSERT OR REPLACE INTO workflows (id, name, display_name, trigger_type, trigger_spec, steps, namespace) VALUES (?,?,?,?,?,?,?)",
                     (wid, name, name, "schedule", json.dumps(spec), "[]", "global"))


def _migrate():
    sql = (ROOT / "memory" / "db" / "migrations" / "036_workflow_timezone_follows_machine.sql").read_text(encoding="utf-8")
    with get_db() as conn:
        conn.executescript(sql)


def test_migration_unpins_only_the_four_seeded_lagos_rows(fresh_db):
    cron = {"type": "cron", "hour": 7, "minute": 0}
    _put("wf-morning-briefing-001", "morning-briefing", {**cron, "timezone": "Africa/Lagos"})
    _put("wf-qa-sweep-001", "qa-sweep", {**cron, "timezone": "Asia/Tokyo"})                      # deliberately changed: kept
    _put("wf-mine", "mine", {**cron, "timezone": "Africa/Lagos"})                                  # yours, not seeded: kept
    _put("wf-client-report-001", "client-report", cron)                                           # already follows: unchanged
    _migrate()
    assert _spec("wf-morning-briefing-001") == cron
    assert _spec("wf-qa-sweep-001")["timezone"] == "Asia/Tokyo"
    assert _spec("wf-mine")["timezone"] == "Africa/Lagos"
    assert _spec("wf-client-report-001") == cron


def test_migration_is_repeatable_and_survives_odd_rows(fresh_db):
    _put("wf-morning-briefing-001", "morning-briefing", {"type": "cron", "hour": 7, "timezone": "Africa/Lagos"})
    with get_db() as conn:
        conn.execute("INSERT INTO workflows (id, name, display_name, trigger_type, trigger_spec, steps) VALUES ('wf-memory-curation-001','mc','mc','schedule','not json','[]')")
    _migrate()
    _migrate()
    assert "timezone" not in _spec("wf-morning-briefing-001")
    with get_db() as conn:
        assert conn.execute("SELECT trigger_spec FROM workflows WHERE id='wf-memory-curation-001'").fetchone()["trigger_spec"] == "not json"


# ---- everything else that used to assume Lagos -----------------------------------------------------------------------

def test_reminders_without_a_zone_use_the_computers(where, fresh_db):
    from core.tools import system_tools as st
    where["zone"] = "Asia/Tokyo"
    tz.effective(refresh=True)
    out = st.call_tool("create_reminder", {"action": "Call Anna", "when": (__import__("datetime").datetime.now() + __import__("datetime").timedelta(days=30)).strftime("%Y-%m-%dT09:00:00")}, namespace="ns-a")
    assert "Asia/Tokyo" in out


def test_status_shows_the_zone_in_use(client, admin_token, where):
    r = client.get("/api/v1/system/status", headers={"Authorization": f"Bearer {admin_token}"}).json
    assert r["timezone"]["timezone"] == "Europe/Berlin" and r["timezone"]["source"] == "detected"


def test_no_shipped_workflow_or_example_pins_lagos():
    offenders = []
    for path in ROOT.rglob("*"):
        rel = path.relative_to(ROOT)
        if not path.is_file() or {"tests", "venv", ".venv", "dist", "data", ".git", "node_modules", "logs", "__pycache__", "migrations"} & set(rel.parts):
            continue
        if path.suffix not in (".py", ".yaml", ".yml", ".example", ".md", ".html", ".bat", ".ps1") and path.name != ".env.example":
            continue
        if path.name == "CHANGELOG.md":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "Africa/Lagos" in text or "Asia/Lagos" in text:
            offenders.append(str(rel))
    assert not offenders, offenders
