"""Show what the MCP connectors would offer to agents, without running an agent.

Usage: python scripts/check_connectors.py
Reads .env and the connectors file (MCP_CONNECTORS_FILE, default data/connectors.json). Starts each configured server
once to list its tools. Prints on/off, any config problem, and per server: namespaces, allow-listed tools, tools offered."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")

from core.tools import connectors  # noqa: E402

if __name__ == "__main__":
    print(json.dumps(connectors.status(), indent=2))
