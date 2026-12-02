"""The project's own MCP package must not be called `mcp`.

The official SDK is imported as `mcp`. A folder named `mcp/` in the project root shadows it whenever the root is on
sys.path (which `python -m ...` and the tests do), so `from mcp import ClientSession` fails and the MCP tool server
reported "mcp package not installed" even with the SDK installed. The project's package is `claudeos_mcp`."""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_no_project_folder_named_mcp():
    assert not (ROOT / "mcp").exists(), "rename it: a folder called mcp/ hides the MCP SDK"
    assert (ROOT / "claudeos_mcp" / "server.py").is_file()


def test_tool_server_builds_when_the_sdk_is_installed():
    pytest.importorskip("mcp.server.fastmcp", reason="MCP SDK (mcp>=1,<2) not installed")
    from claudeos_mcp.server import build_server
    assert build_server() is not None
