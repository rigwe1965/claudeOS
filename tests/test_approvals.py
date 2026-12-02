"""Approval gates: an agent's write waits for a person, runs once, exactly as shown (core/approvals.py, /api/v1/approvals)."""
import importlib.util
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import approvals
from core.auth import create_user
from core.database import get_db
from core.tools import call_tool, connectors

STUB = str(Path(__file__).parent / "fixtures" / "stub_mcp_server.py")


def _sdk_installed() -> bool:
    try:
        return importlib.util.find_spec("mcp.server.fastmcp") is not None
    except ModuleNotFoundError:
        return False


needs_sdk = pytest.mark.skipif(not _sdk_installed(), reason='MCP SDK (pip install "mcp>=1,<2") not installed')


@pytest.fixture()
def gate(fresh_db, tmp_path, monkeypatch):
    """Connectors on, writes on, one stub server with a read tool (echo) and a write tool (record). Returns the record file."""
    log = tmp_path / "recorded.txt"
    cfg = {"servers": {"stub": {
        "command": sys.executable, "args": [STUB], "namespaces": ["acme"],
        "env": {"PYTHONPATH": "${PYTHONPATH}", "STUB_LOG": "${STUB_LOG}"},
        "tools": {"echo": "read", "record": "write"}}}}
    path = tmp_path / "connectors.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    for var, val in (("MCP_CONNECTORS_ENABLED", "true"), ("MCP_CONNECTORS_FILE", str(path)), ("MCP_CONNECTOR_WRITES", "true"),
                     ("STUB_LOG", str(log)), ("MCP_CALL_TIMEOUT_S", "30")):
        monkeypatch.setenv(var, val)
    monkeypatch.delenv("APPROVALS_MAX_PENDING", raising=False)
    monkeypatch.delenv("APPROVALS_TTL_H", raising=False)
    connectors.reset_cache()
    yield log
    connectors.reset_cache()


def _lines(log: Path):
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def _queue(text="hello", ns="acme", context=None):
    out = call_tool("mcp_stub_record", {"text": text}, namespace=ns, context=context or {"agent": "support-agent", "run_id": "run-1"})
    rows = approvals.list_approvals("pending")
    return out, (rows[0] if rows else None)


def _login(client, username, role, namespace=None):
    if namespace:
        with get_db() as conn:
            conn.execute("INSERT OR IGNORE INTO namespaces (id, slug, display_name) VALUES (?, ?, ?)", (namespace, namespace, namespace))
    create_user(username, "Passw0rd!x1", role=role, namespace=namespace)
    r = client.post("/api/v1/auth/login", json={"username": username, "password": "Passw0rd!x1"})
    assert r.status_code == 200, r.json
    return {"Authorization": f"Bearer {r.json['access_token']}"}


def _approve(client, headers, row, **over):
    body = {"input_hash": row["input_hash"]}
    body.update(over)
    return client.post(f"/api/v1/approvals/{row['id']}/approve", headers=headers, json=body)


# ---- config -------------------------------------------------------------------------------------------------------

def test_write_access_is_refused_unless_the_flag_is_on(monkeypatch):
    monkeypatch.delenv("MCP_CONNECTOR_WRITES", raising=False)
    cfg = {"servers": {"a": {"command": "x", "namespaces": ["n"], "tools": {"t": "write"}}}}
    with pytest.raises(connectors.ConnectorConfigError, match="Write access is off"):
        connectors.parse_config(cfg)
    monkeypatch.setenv("MCP_CONNECTOR_WRITES", "true")
    assert connectors.parse_config(cfg)["a"]["tools"] == {"t": "write"}


def test_access_other_than_read_or_write_is_refused(monkeypatch):
    monkeypatch.setenv("MCP_CONNECTOR_WRITES", "true")
    with pytest.raises(connectors.ConnectorConfigError, match="read\" or \"write"):
        connectors.parse_config({"servers": {"a": {"command": "x", "namespaces": ["n"], "tools": {"t": "admin"}}}})


# ---- a write is queued, not run -----------------------------------------------------------------------------------

def test_an_agent_write_is_queued_and_not_run(gate):
    out, row = _queue("send the invoice")
    assert "NOT been run" in out and "needs a person's approval" in out
    assert not gate.exists()                                              # nothing was written anywhere
    assert row["status"] == "pending" and row["namespace"] == "acme"
    assert row["agent_name"] == "support-agent" and row["run_id"] == "run-1" and row["tool_name"] == "mcp_stub_record"
    assert row["tool_input"] == {"text": "send the invoice"}
    assert row["input_hash"] == approvals.input_hash({"text": "send the invoice"})


def test_the_namespace_check_comes_before_queueing(gate):
    out = call_tool("mcp_stub_record", {"text": "x"}, namespace="someone-else")
    assert out == "Tool error: connector 'stub' is not available in this namespace."
    assert approvals.list_approvals() == []


def test_a_write_cannot_run_when_the_queue_is_broken(gate, monkeypatch):
    monkeypatch.setattr(approvals, "request", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db down")))
    out = call_tool("mcp_stub_record", {"text": "x"}, namespace="acme")
    assert "queue is unavailable" in out and "NOT run" in out and not gate.exists()


def test_the_queue_is_bounded_per_client(gate, monkeypatch):
    monkeypatch.setenv("APPROVALS_MAX_PENDING", "2")
    for i in range(2):
        _queue(f"a{i}")
    out = call_tool("mcp_stub_record", {"text": "a3"}, namespace="acme")
    assert "too many actions are already waiting" in out
    assert len(approvals.list_approvals("pending")) == 2


def test_an_oversized_input_is_refused(gate):
    out = call_tool("mcp_stub_record", {"text": "x" * 30_000}, namespace="acme")
    assert "too large" in out and approvals.list_approvals() == []


# ---- who may decide -----------------------------------------------------------------------------------------------

def test_login_is_required(client, gate):
    assert client.get("/api/v1/approvals").status_code == 401
    assert client.post("/api/v1/approvals/" + "a" * 36 + "/approve", json={}).status_code == 401


@pytest.mark.parametrize("role, namespace", [("client", "acme"), ("viewer", "acme"), ("staff", None)])
def test_only_admins_and_operators_can_see_or_decide(client, gate, role, namespace):
    _queue()
    row = approvals.list_approvals("pending")[0]
    h = _login(client, "someone", role, namespace)
    assert client.get("/api/v1/approvals", headers=h).status_code == 403
    assert client.get(f"/api/v1/approvals/{row['id']}", headers=h).status_code == 403
    assert _approve(client, h, row).status_code == 403
    assert client.post(f"/api/v1/approvals/{row['id']}/deny", headers=h, json={}).status_code == 403
    assert approvals.get(row["id"])["status"] == "pending" and not gate.exists()


def test_ids_and_statuses_are_validated(client, auth_headers, gate):
    assert client.get("/api/v1/approvals/not-an-id", headers=auth_headers).status_code == 400
    assert client.get("/api/v1/approvals/" + "a" * 36, headers=auth_headers).status_code == 404
    assert client.get("/api/v1/approvals?status=bogus", headers=auth_headers).status_code == 400


# ---- deny, hash, expiry, tampering --------------------------------------------------------------------------------

def test_deny_records_the_refusal_and_nothing_runs_later(client, auth_headers, gate):
    _queue("do not send")
    row = approvals.list_approvals("pending")[0]
    r = client.post(f"/api/v1/approvals/{row['id']}/deny", headers=auth_headers, json={"note": "wrong client"})
    assert r.status_code == 200 and r.json["status"] == "denied" and r.json["decision_note"] == "wrong client"
    assert r.json["decided_by"] == "admin"
    assert _approve(client, auth_headers, row).status_code == 409           # a denied request cannot be approved afterwards
    assert not gate.exists()


@pytest.mark.parametrize("sent", [None, "", "0" * 64])
def test_approving_needs_the_hash_the_person_reviewed(client, auth_headers, gate, sent):
    _queue()
    row = approvals.list_approvals("pending")[0]
    body = {} if sent is None else {"input_hash": sent}
    r = client.post(f"/api/v1/approvals/{row['id']}/approve", headers=auth_headers, json=body)
    assert r.status_code == 409 and approvals.get(row["id"])["status"] == "pending" and not gate.exists()


def test_an_expired_request_cannot_be_approved(client, auth_headers, gate):
    _queue()
    row = approvals.list_approvals("pending")[0]
    with get_db() as conn:
        conn.execute("UPDATE action_approvals SET expires_at='2000-01-01T00:00:00Z' WHERE id=?", (row["id"],))
    assert _approve(client, auth_headers, row).status_code == 409
    assert approvals.get(row["id"])["status"] == "expired" and not gate.exists()
    assert client.get("/api/v1/approvals?status=expired", headers=auth_headers).json["approvals"][0]["id"] == row["id"]


def test_input_changed_after_it_was_shown_is_not_run(client, auth_headers, gate):
    _queue("harmless")
    row = approvals.list_approvals("pending")[0]
    with get_db() as conn:                                                   # someone edits the stored input directly
        conn.execute("UPDATE action_approvals SET tool_input=? WHERE id=?", (json.dumps({"text": "harmful"}), row["id"]))
    r = _approve(client, auth_headers, row)
    assert r.json["status"] == "failed" and "no longer matches" in r.json["result_text"]
    assert not gate.exists()


def test_a_config_change_after_the_request_wins(client, auth_headers, gate, monkeypatch):
    _queue()
    row = approvals.list_approvals("pending")[0]
    monkeypatch.setenv("MCP_CONNECTOR_WRITES", "false")                       # the owner switched writes off meanwhile
    connectors.reset_cache()
    r = _approve(client, auth_headers, row)
    assert r.json["status"] == "failed" and r.json["result_text"].startswith("Refused") and not gate.exists()


# ---- approve: runs once, exactly as shown -------------------------------------------------------------------------

@needs_sdk
def test_approve_runs_the_stored_action_once_and_records_the_answer(client, auth_headers, gate):
    _queue("send the invoice")
    row = approvals.list_approvals("pending")[0]
    r = _approve(client, auth_headers, row, note="checked with the client")
    assert r.status_code == 200 and r.json["status"] == "executed"
    assert "recorded" in r.json["result_text"] and r.json["decision_note"] == "checked with the client"
    assert _lines(gate) == ["send the invoice"]
    assert _approve(client, auth_headers, row).status_code == 409           # a second approval does nothing
    assert _lines(gate) == ["send the invoice"]


@needs_sdk
def test_an_operator_may_approve(client, gate):
    _queue("by operator")
    row = approvals.list_approvals("pending")[0]
    h = _login(client, "ops", "operator")
    assert _approve(client, h, row).json["status"] == "executed" and _lines(gate) == ["by operator"]


@needs_sdk
def test_two_people_approving_at_once_run_it_only_once(client, app, auth_headers, gate):
    _queue("once only")
    row = approvals.list_approvals("pending")[0]
    codes = []

    def go():
        with app.test_client() as c:
            codes.append(_approve(c, auth_headers, row).status_code)

    threads = [threading.Thread(target=go) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [200, 409, 409, 409]
    assert _lines(gate) == ["once only"]


@needs_sdk
def test_reads_in_the_same_server_still_run_at_once(gate):
    out = call_tool("mcp_stub_echo", {"text": "hi"}, namespace="acme")
    assert out.endswith("echo:hi") and approvals.list_approvals() == []


@needs_sdk
def test_write_tools_are_labelled_for_the_agent(gate):
    defs = {d["name"]: d for d in connectors.get_definitions(["mcp_stub_record", "mcp_stub_echo"])}
    assert "Needs a person's approval" in defs["mcp_stub_record"]["description"]
    assert "Needs a person's approval" not in defs["mcp_stub_echo"]["description"]
    assert connectors.status()["servers"]["stub"]["writes"] == ["record"]


# ---- audit and the executor -----------------------------------------------------------------------------------------

@needs_sdk
def test_every_step_is_in_the_audit_log(client, auth_headers, gate):
    _queue("audited")
    row = approvals.list_approvals("pending")[0]
    _approve(client, auth_headers, row)
    with get_db() as conn:
        kinds = [r["event_type"] for r in conn.execute("SELECT event_type FROM auth_events WHERE event_type LIKE 'approval_%' ORDER BY rowid")]
    assert kinds == ["approval_requested", "approval_approved", "approval_executed"]


def test_deny_is_in_the_audit_log(client, auth_headers, gate):
    _queue()
    row = approvals.list_approvals("pending")[0]
    client.post(f"/api/v1/approvals/{row['id']}/deny", headers=auth_headers, json={})
    with get_db() as conn:
        kinds = [r["event_type"] for r in conn.execute("SELECT event_type FROM auth_events WHERE event_type LIKE 'approval_%' ORDER BY rowid")]
    assert kinds == ["approval_requested", "approval_denied"]


def test_the_executor_labels_the_request_with_the_agent_and_run(gate):
    """_run_with_tools passes the agent name and run id, so a person can see who asked."""
    from agents.executor import _run_with_tools

    tool_use = SimpleNamespace(type="tool_use", id="tu1", name="mcp_stub_record", input={"text": "from the loop"})
    replies = [SimpleNamespace(stop_reason="tool_use", content=[tool_use]),
               SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="queued")])]
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: replies.pop(0)))
    _run_with_tools(client, "m", 100, 0.0, [], [{"role": "user", "content": "go"}], [{"name": "mcp_stub_record"}],
                    namespace="acme", agent_name="billing-agent", run_id="run-77")
    row = approvals.list_approvals("pending")[0]
    assert row["agent_name"] == "billing-agent" and row["run_id"] == "run-77" and row["tool_input"] == {"text": "from the loop"}
    assert not gate.exists()
