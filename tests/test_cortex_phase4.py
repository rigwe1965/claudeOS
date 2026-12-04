"""Cortex phase 4: Cortex may propose one narrow action through the approval gate; only a person's approval makes it run.

The proposal is an ordinary approval request (core/approvals.py), so hash, once-only, expiry and audit come from the gate. These tests
prove the new parts: it is off by default, Cortex cannot approve, nothing runs before approval, the action re-checks everything, and
one client's proposal can never touch another client's workflow."""
import json
import re
from pathlib import Path
from unittest.mock import patch

import pytest

from core import approvals
from core.database import get_db
from cortex import brain, proposals

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def cx(fresh_db, monkeypatch):
    for name in ("CORTEX_ENABLED", "CORTEX_PROPOSE", "CORTEX_MAX_PROPOSALS_PER_CYCLE", "CORTEX_LLM", "APPROVALS_NOTIFY", "APPROVALS_MAX_PENDING"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CORTEX_ENABLED", "true")
    return monkeypatch


def _on(mp):
    mp.setenv("CORTEX_PROPOSE", "true")


def _ns(slug):
    with get_db() as conn:
        conn.execute("INSERT OR IGNORE INTO namespaces (id, slug, display_name) VALUES (?, ?, ?)", (slug, slug, slug))


def _workflow(name, ns="acme", failed=3, enabled=1, trigger="manual"):
    _ns(ns)
    with get_db() as conn:
        conn.execute("INSERT INTO workflows (id, name, display_name, trigger_type, namespace, enabled) VALUES (?,?,?,?,?,?)",
                     (f"id-{name}", name, name, trigger, ns, enabled))
        for n in range(failed):
            conn.execute("INSERT INTO workflow_runs (id, workflow_id, status, started_at) VALUES (?,?,?,datetime('now'))",
                         (f"{name}-r{n}", f"id-{name}", "failed"))


def _enabled(name):
    with get_db() as conn:
        return bool(conn.execute("SELECT enabled FROM workflows WHERE name = ?", (name,)).fetchone()["enabled"])


def _queue(**kw):
    return approvals.list_approvals(**kw)


def _approve(aid, who="ann"):
    return approvals.decide(aid, True, who, seen_hash=approvals.get(aid)["input_hash"])


# ---- off by default -----------------------------------------------------------------------------------------------

def test_off_by_default_and_cortex_off_means_proposals_off(cx):
    _workflow("sync")
    out = brain.run_cycle()
    assert out["created"] == 1 and out["proposed"] == 0 and _queue() == []
    cx.delenv("CORTEX_ENABLED")
    cx.setenv("CORTEX_PROPOSE", "true")
    assert proposals.enabled() is False                                   # CORTEX_PROPOSE alone is not enough


def test_dry_run_shows_what_would_be_proposed_and_writes_nothing(cx):
    _workflow("sync")
    out = brain.run_cycle(dry_run=True)
    assert out["would_propose"] == [{"namespace": "acme", "action": "pause_workflow", "workflow": "sync"}] and out["proposed"] == 0
    _on(cx)
    brain.run_cycle(dry_run=True)
    assert _queue() == [] and brain.list_insights() == []


# ---- proposing ----------------------------------------------------------------------------------------------------

def test_a_failing_workflow_gets_one_pending_proposal_and_nothing_runs(cx):
    _on(cx)
    _workflow("sync", trigger="schedule")
    out = brain.run_cycle()
    assert out["proposed"] == 1
    [a] = _queue()
    assert (a["status"], a["server"], a["tool"], a["agent_name"], a["namespace"]) == ("pending", "@cortex", "pause_workflow", "cortex", "acme")
    assert a["tool_input"] == {"workflow": "sync", "reason": proposals.REASON}
    assert _enabled("sync") is True                                       # a proposal changes nothing
    [i] = brain.list_insights()
    assert i["proposal_id"] == a["id"] and a["run_id"] == i["id"]
    brain.run_cycle()                                                     # same problem next look: no second proposal
    assert len(_queue()) == 1


def test_only_a_failing_enabled_workflow_in_the_same_client_is_proposed(cx):
    _on(cx)
    _workflow("paused", enabled=0)
    _workflow("ok", failed=1)                                             # one failure is not "keeps failing"
    assert brain.run_cycle()["proposed"] == 0 and _queue() == []


def test_other_problem_kinds_get_no_proposal(cx):
    _on(cx)
    _ns("acme")
    with get_db() as conn:
        conn.execute("INSERT INTO tickets (id, namespace, created_by, title, description, status, priority, sla_due_at) VALUES "
                     "('t1','acme','u','T','d','open',2,'2000-01-01 00:00:00')")
    out = brain.run_cycle()
    assert out["created"] == 1 and out["proposed"] == 0 and _queue() == []


def test_per_cycle_cap_and_queue_cap_are_respected(cx):
    _on(cx)
    cx.setenv("CORTEX_MAX_PROPOSALS_PER_CYCLE", "2")
    for n in range(4):
        _workflow(f"w{n}")
    assert brain.run_cycle()["proposed"] == 2 and len(_queue()) == 2
    cx.setenv("APPROVALS_MAX_PENDING", "2")                               # the gate's own per-client cap still applies
    assert brain.run_cycle()["proposed"] == 0 and len(_queue()) == 2
    assert len(brain.list_insights()) == 4                                # insights are never lost because a proposal was refused


def test_a_proposal_failure_never_costs_an_insight(cx):
    _on(cx)
    _workflow("sync")
    with patch("cortex.proposals.propose", side_effect=RuntimeError("boom")):
        out = brain.run_cycle()
    assert out["created"] == 1 and out["proposed"] == 0 and len(brain.list_insights()) == 1


# ---- only a person's approval makes it run ------------------------------------------------------------------------

def test_approving_pauses_the_workflow_once_and_audits(cx):
    _on(cx)
    _workflow("sync", trigger="schedule")
    brain.run_cycle()
    [a] = _queue()
    with patch("workflows.scheduler.unschedule_workflow") as unschedule:
        done = _approve(a["id"])
    assert done["status"] == "executed" and "Paused sync" in done["result_text"] and _enabled("sync") is False
    unschedule.assert_called_once_with("sync")
    with pytest.raises(approvals.ApprovalError):                          # once: a second approval is refused
        _approve(a["id"])
    with get_db() as conn:
        events = {r["event_type"] for r in conn.execute("SELECT event_type FROM auth_events")}
    assert {"approval_requested", "approval_approved", "approval_executed", "cortex_workflow_paused"} <= events


def test_denying_changes_nothing(cx):
    _on(cx)
    _workflow("sync")
    brain.run_cycle()
    [a] = _queue()
    assert approvals.decide(a["id"], False, "ann")["status"] == "denied" and _enabled("sync") is True


def test_approving_needs_the_hash_that_was_shown(cx):
    _on(cx)
    _workflow("sync")
    brain.run_cycle()
    [a] = _queue()
    with pytest.raises(approvals.ApprovalError):
        approvals.decide(a["id"], True, "ann", seen_hash="0" * 64)
    assert _enabled("sync") is True


def test_a_tampered_stored_input_is_refused_by_the_gate(cx):
    _on(cx)
    _workflow("sync")
    _workflow("other")
    brain.run_cycle()
    a = next(x for x in _queue() if x["tool_input"]["workflow"] == "sync")
    with get_db() as conn:
        conn.execute("UPDATE action_approvals SET tool_input = ? WHERE id = ?", (json.dumps({"workflow": "other", "reason": "x"}), a["id"]))
    done = approvals.decide(a["id"], True, "ann", seen_hash=a["input_hash"])
    assert done["status"] == "failed" and _enabled("other") is True and _enabled("sync") is True


def test_the_switch_off_also_stops_a_waiting_proposal(cx):
    _on(cx)
    _workflow("sync")
    brain.run_cycle()
    [a] = _queue()
    cx.delenv("CORTEX_PROPOSE")
    done = _approve(a["id"])
    assert done["status"] == "failed" and "switched off" in done["result_text"] and _enabled("sync") is True


def test_one_clients_proposal_cannot_pause_another_clients_workflow(cx):
    _on(cx)
    _workflow("theirs", ns="beta")
    ok, text = proposals.run_action("pause_workflow", {"workflow": "theirs", "reason": proposals.REASON}, "acme")
    assert ok is False and "different client" in text and _enabled("theirs") is True


@pytest.mark.parametrize("tool,tool_input", [
    ("delete_workflow", {"workflow": "sync", "reason": "x"}),
    ("pause_workflow", {"workflow": "sync"}),
    ("pause_workflow", {"workflow": "sync", "reason": "x", "extra": 1}),
    ("pause_workflow", {"workflow": "", "reason": "x"}),
    ("pause_workflow", {"workflow": 5, "reason": "x"}),
    ("pause_workflow", "sync"),
    ("pause_workflow", {"workflow": "x" * 500, "reason": "x"}),
])
def test_the_action_rechecks_its_input_and_only_knows_its_own_actions(cx, tool, tool_input):
    _on(cx)
    _workflow("sync")
    ok, _ = proposals.run_action(tool, tool_input, "acme")
    assert ok is False and _enabled("sync") is True


def test_a_workflow_that_vanished_or_is_already_paused_is_handled(cx):
    _on(cx)
    assert proposals.run_action("pause_workflow", {"workflow": "gone", "reason": "x"}, "acme")[0] is False
    _workflow("sync", enabled=0)
    ok, text = proposals.run_action("pause_workflow", {"workflow": "sync", "reason": "x"}, "acme")
    assert ok is True and "already paused" in text


# ---- the gate for everyone else is unchanged ----------------------------------------------------------------------

def test_a_connector_named_like_cortex_cannot_be_confused_with_it():
    from core.tools import connectors
    assert not connectors._SERVER_NAME.match(proposals.SERVER)            # "@" is not allowed in a connector name


def test_connector_approvals_still_go_to_the_connector(cx):
    aid, _ = approvals.request("acme", "agent", "run1", "mcp_files_write", "files", "write", {"a": 1})
    with patch("core.tools.connectors.run_approved", return_value=(True, "done")) as run, patch("cortex.proposals.run_action") as cortex_run:
        done = approvals.decide(aid, True, "ann", seen_hash=approvals.get(aid)["input_hash"])
    assert done["status"] == "executed" and run.called and not cortex_run.called


# ---- Cortex itself still cannot act -------------------------------------------------------------------------------

def test_cortex_can_queue_a_proposal_but_never_decide_or_run_one():
    for path in (ROOT / "cortex").glob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "approvals.decide" not in text and "run_approved" not in text, path.name
        if path.name != "proposals.py":
            assert "approvals.request" not in text and "from core import approvals" not in text, path.name
    text = (ROOT / "cortex" / "proposals.py").read_text(encoding="utf-8")
    assert len(re.findall(r"approvals\.request\(", text)) == 1


def test_the_only_workflow_change_is_the_pause_and_nothing_is_deleted():
    text = (ROOT / "cortex" / "proposals.py").read_text(encoding="utf-8")
    assert not re.search(r'"\s*(DELETE|DROP|INSERT|UPDATE)\b', text)      # no SQL writes at all: it goes through the workflow registry
    assert "enabled = False" in text and text.count("registry.upsert(") == 1


# ---- the real path a person takes ---------------------------------------------------------------------------------

def test_end_to_end_through_the_approvals_api(client, auth_headers, cx):
    _on(cx)
    _workflow("sync")
    run = client.post("/api/v1/cortex/run", headers=auth_headers, json={"dry_run": False})
    assert run.status_code == 200 and run.json["proposed"] == 1
    status = client.get("/api/v1/cortex/status", headers=auth_headers).json
    assert status["propose"] is True
    listing = client.get("/api/v1/approvals?status=pending", headers=auth_headers).json["approvals"]
    [a] = listing
    assert a["tool_name"] == "cortex_pause_workflow" and a["tool_input"]["workflow"] == "sync" and _enabled("sync") is True
    bad = client.post(f"/api/v1/approvals/{a['id']}/approve", headers=auth_headers, json={"input_hash": "0" * 64})
    assert bad.status_code == 409 and _enabled("sync") is True
    ok = client.post(f"/api/v1/approvals/{a['id']}/approve", headers=auth_headers, json={"input_hash": a["input_hash"]})
    assert ok.status_code == 200 and ok.json["status"] == "executed" and _enabled("sync") is False
    assert client.post(f"/api/v1/approvals/{a['id']}/approve", headers=auth_headers, json={"input_hash": a["input_hash"]}).status_code == 409
