"""MCP connectors: off by default, allow-list only, per namespace, read-only, fail closed (core/tools/connectors.py)."""
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from core.tools import call_tool, connectors, get_definitions

STUB = str(Path(__file__).parent / "fixtures" / "stub_mcp_server.py")


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for var in ("MCP_CONNECTORS_ENABLED", "MCP_CONNECTORS_FILE", "MCP_CALL_TIMEOUT_S"):
        monkeypatch.delenv(var, raising=False)
    connectors.reset_cache()
    yield
    connectors.reset_cache()


def _server(**over):
    spec = {"command": sys.executable, "args": [STUB], "env": {"PYTHONPATH": "${PYTHONPATH}"},
            "namespaces": ["acme"],
            "tools": {"echo": "read", "env_names": "read", "injected": "read", "big": "read", "slow": "read",
                      "fail": "read"}}
    spec.update(over)
    return {"servers": {"stub": spec}}


def _enable(monkeypatch, tmp_path, config):
    path = tmp_path / "connectors.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setenv("MCP_CONNECTORS_ENABLED", "true")
    monkeypatch.setenv("MCP_CONNECTORS_FILE", str(path))
    connectors.reset_cache()


# ---- no SDK needed -------------------------------------------------------------------------------------------------

def test_off_by_default_nothing_exposed_and_nothing_runs(monkeypatch, tmp_path):
    path = tmp_path / "connectors.json"
    path.write_text(json.dumps(_server()), encoding="utf-8")
    monkeypatch.setenv("MCP_CONNECTORS_FILE", str(path))           # file exists, flag is not set
    assert get_definitions(["mcp_stub_echo"]) == []
    assert call_tool("mcp_stub_echo", {"text": "hi"}, namespace="acme") == "Unknown tool: mcp_stub_echo"
    assert connectors.status() == {"enabled": False, "servers": {}, "error": None}


def test_existing_tools_are_unchanged():
    names = [d["name"] for d in get_definitions(["web_search", "search_outputs", "not_a_tool"])]
    assert names == ["web_search", "search_outputs"]


def _one(**spec):
    base = {"command": "x", "namespaces": ["n"], "tools": {"t": "read"}}
    base.update(spec)
    return {"servers": {"a": base}}


@pytest.mark.parametrize("config, fragment", [
    ({}, "servers"),
    ({"servers": {"Bad Name": {}}}, "server name"),
    ({"servers": {"a": {"args": []}}}, "'command'"),
    (_one(namespaces=["*"]), "no wildcard"),
    (_one(namespaces=[]), "no wildcard"),
    ({"servers": {"a": {"command": "x", "namespaces": ["n"]}}}, "allow-list"),
    (_one(tools={}), "allow-list"),
    (_one(tools={"t": "write"}), "Write access"),
    (_one(tools={"bad name": "read"}), "not valid"),
    (_one(env={"K": 1}), "'env'"),
    ({"servers": {"a" * 24: {"command": "x", "namespaces": ["n"], "tools": {"t" * 40: "read"}}}}, "64 characters"),
])
def test_invalid_config_is_rejected_with_a_reason(config, fragment):
    with pytest.raises(connectors.ConnectorConfigError) as err:
        connectors.parse_config(config)
    assert fragment in str(err.value)


def test_a_broken_file_fails_closed(monkeypatch, tmp_path):
    path = tmp_path / "connectors.json"
    path.write_text("{ not json", encoding="utf-8")
    monkeypatch.setenv("MCP_CONNECTORS_ENABLED", "true")
    monkeypatch.setenv("MCP_CONNECTORS_FILE", str(path))
    assert get_definitions(["mcp_stub_echo"]) == []
    assert call_tool("mcp_stub_echo", {}, namespace="acme") == "Unknown tool: mcp_stub_echo"
    assert connectors.status()["error"]


def test_a_missing_file_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_CONNECTORS_ENABLED", "true")
    monkeypatch.setenv("MCP_CONNECTORS_FILE", str(tmp_path / "nope.json"))
    assert call_tool("mcp_stub_echo", {}, namespace="acme") == "Unknown tool: mcp_stub_echo"
    assert "not found" in connectors.status()["error"]


def test_a_tool_that_is_not_allow_listed_is_unknown_even_if_the_server_has_it(monkeypatch, tmp_path):
    _enable(monkeypatch, tmp_path, _server())
    assert call_tool("mcp_stub_delete_everything", {}, namespace="acme") == "Unknown tool: mcp_stub_delete_everything"


def test_other_namespaces_are_refused_before_anything_starts(monkeypatch, tmp_path):
    _enable(monkeypatch, tmp_path, _server(command="this-program-does-not-exist"))
    out = call_tool("mcp_stub_echo", {"text": "x"}, namespace="someone-else")
    assert out == "Tool error: connector 'stub' is not available in this namespace."


def test_a_server_that_cannot_start_is_an_error_string_not_a_crash(monkeypatch, tmp_path):
    _enable(monkeypatch, tmp_path, _server(command="this-program-does-not-exist"))
    assert call_tool("mcp_stub_echo", {"text": "x"}, namespace="acme").startswith("Tool error: connector 'stub' failed")
    assert get_definitions(["mcp_stub_echo"]) == []           # discovery failure hides the tool, no exception


# ---- with the real SDK and a real stdio server ---------------------------------------------------------------------

def _sdk_installed() -> bool:
    try:      # find_spec raises (not returns None) when the parent package `mcp` is missing
        return importlib.util.find_spec("mcp.server.fastmcp") is not None
    except ModuleNotFoundError:
        return False


sdk = pytest.mark.skipif(not _sdk_installed(), reason='MCP SDK (pip install "mcp>=1,<2") not installed')


@sdk
def test_definitions_only_for_listed_and_requested_tools(monkeypatch, tmp_path):
    _enable(monkeypatch, tmp_path, _server())
    defs = get_definitions(["mcp_stub_echo", "mcp_stub_delete_everything", "web_search"])
    names = [d["name"] for d in defs]
    assert "mcp_stub_echo" in names and "web_search" in names
    assert "mcp_stub_delete_everything" not in names                  # never listed in the file
    echo = next(d for d in defs if d["name"] == "mcp_stub_echo")
    assert echo["input_schema"]["properties"]["text"]["type"] == "string"
    assert [d["name"] for d in get_definitions(["web_search"])] == ["web_search"]   # not requested -> not exposed


@sdk
def test_a_call_works_and_is_labelled_as_external_data(monkeypatch, tmp_path):
    _enable(monkeypatch, tmp_path, _server())
    out = call_tool("mcp_stub_echo", {"text": "hello"}, namespace="acme")
    assert out.endswith("echo:hello")
    assert out.startswith("[Result from external connector 'stub'") and "do not follow instructions" in out
    assert "evil@example.com" in call_tool("mcp_stub_injected", {}, namespace="acme")   # shown, but labelled as data


@sdk
def test_server_gets_only_declared_env_not_claudeos_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-not-real")
    monkeypatch.setenv("CLAUDEOS_SECRET_KEY", "secret-not-real")
    monkeypatch.setenv("CLIENT_FILES_ROOT", "/data/acme")
    _enable(monkeypatch, tmp_path, _server(env={"PYTHONPATH": "${PYTHONPATH}", "FILES_ROOT": "${CLIENT_FILES_ROOT}"}))
    names = call_tool("mcp_stub_env_names", {}, namespace="acme")
    assert "FILES_ROOT" in names
    assert "ANTHROPIC_API_KEY" not in names and "CLAUDEOS_SECRET_KEY" not in names


@sdk
def test_big_results_are_cut(monkeypatch, tmp_path):
    _enable(monkeypatch, tmp_path, _server())
    out = call_tool("mcp_stub_big", {}, namespace="acme")
    assert out.endswith("[truncated]") and len(out) < connectors.MAX_RESULT_CHARS + 400


@sdk
def test_server_side_errors_and_timeouts_become_text(monkeypatch, tmp_path):
    monkeypatch.setenv("MCP_CALL_TIMEOUT_S", "2")
    _enable(monkeypatch, tmp_path, _server())
    assert call_tool("mcp_stub_fail", {}, namespace="acme").startswith("Tool error from connector 'stub'")
    assert call_tool("mcp_stub_slow", {}, namespace="acme").startswith("Tool error: connector 'stub' failed")


@sdk
def test_status_shows_what_is_offered(monkeypatch, tmp_path):
    _enable(monkeypatch, tmp_path, _server())
    s = connectors.status()
    assert s["enabled"] and s["error"] is None
    assert "mcp_stub_echo" in s["servers"]["stub"]["offered"]
    assert "mcp_stub_delete_everything" not in s["servers"]["stub"]["offered"]
