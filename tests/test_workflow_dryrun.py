"""Workflow dry run: reports problems, and never runs anything."""
from __future__ import annotations

import pytest

from core.utils import new_id
from workflows.schemas import WorkflowDefinition, WorkflowStep


@pytest.fixture(autouse=True)
def _db(fresh_db):
    pass


@pytest.fixture()
def admin_headers(client):
    from core.auth import create_user
    create_user("admin", "Admin1234!", role="admin", namespace=None)
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": "Admin1234!"})
    return {"Authorization": f"Bearer {r.json['access_token']}"}


def _agent(name="dr-agent", enabled=True, lock=None):
    from agents.registry import upsert
    from agents.schemas import AgentDefinition
    upsert(AgentDefinition(id=new_id(), name=name, display_name=name, system_prompt="x",
                           enabled=enabled, namespace_lock=lock, max_tokens=1000))


def _wf(steps, name="dr-wf", **kw):
    from workflows.registry import upsert
    wf = WorkflowDefinition(id=new_id(), name=name, display_name=name, steps=steps, **kw)
    upsert(wf)
    return wf


def _step(sid="a", agent="dr-agent", prompt="hello", **kw):
    return WorkflowStep(step_id=sid, agent_name=agent, prompt_template=prompt, **kw)


def _msgs(res):
    out = [p["message"] for p in res["problems"]]
    for s in res["steps"]:
        out += [i["message"] for i in s["issues"]]
    return out


def test_clean_workflow_is_ok():
    from workflows.dryrun import dry_run
    _agent()
    res = dry_run(_wf([_step("a", prompt="topic {topic}"), _step("b", prompt="{output_a} {previous_output}", depends_on=["a"])]),
                  {"topic": "x"})
    assert res["ok"] and _msgs(res) == []
    assert res["estimate"]["max_output_tokens"] == 2000
    assert res["steps"][1]["prompt_preview"] == "<output of a> <output of a>"


def test_missing_and_disabled_agent_and_lock():
    from workflows.dryrun import dry_run
    _agent("off", enabled=False)
    _agent("locked", lock="other")
    res = dry_run(_wf([_step("a", agent="ghost"), _step("b", agent="off"), _step("c", agent="locked")]))
    assert not res["ok"]
    text = " ".join(_msgs(res))
    assert "does not exist" in text and "is disabled" in text and "locked to namespace" in text


def test_bad_dependency_and_duplicate_and_empty():
    from workflows.dryrun import dry_run
    _agent()
    res = dry_run(_wf([_step("a", depends_on=["z"]), _step("a")]))
    text = " ".join(_msgs(res))
    assert not res["ok"] and "not an earlier step" in text and "used twice" in text
    assert "no steps" in " ".join(_msgs(dry_run(_wf([], name="empty"))))


def test_unfilled_placeholders_warn_but_stay_ok():
    from workflows.dryrun import dry_run
    _agent()
    res = dry_run(_wf([_step("a", prompt="{nope} {output_b} {previous_output}"), _step("b")]))
    text = " ".join(_msgs(res))
    assert res["ok"]
    assert "{nope}" in text and "that step runs later" in text and "first step" in text


def test_bad_schedule_is_error():
    from workflows.dryrun import dry_run
    _agent()
    res = dry_run(_wf([_step()], trigger_type="schedule", trigger_spec={"type": "weekly"}))
    assert not res["ok"] and "Unknown schedule type" in " ".join(_msgs(res))


def test_never_runs_anything(client, admin_headers, monkeypatch):
    import agents.dispatcher as d
    import workflows.pipeline as p

    def boom(*a, **k):
        raise AssertionError("dry run must not run anything")
    monkeypatch.setattr(d, "dispatch", boom)
    monkeypatch.setattr(p, "run", boom)
    monkeypatch.setattr(p, "create_run_record", boom)
    _agent()
    _wf([_step()])
    r = client.post("/api/v1/workflows/dr-wf/dry-run", json={}, headers=admin_headers)
    assert r.status_code == 200 and r.json["ok"]
    from core.database import get_db
    with get_db() as db:
        assert db.execute("SELECT COUNT(*) FROM workflow_runs").fetchone()[0] == 0


def test_api_404_and_requires_auth(client, admin_headers):
    assert client.post("/api/v1/workflows/nope/dry-run", json={}, headers=admin_headers).status_code == 404
    assert client.post("/api/v1/workflows/nope/dry-run", json={}).status_code == 401
