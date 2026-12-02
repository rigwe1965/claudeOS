# Connectors: use external MCP servers from your agents

ClaudeOS agents can call tools that live in other programs (a files server, Gmail, Slack, a CRM) through the Model Context
Protocol (MCP). You do not need a built-in catalogue: pick an existing MCP server, allow-list the few tools you trust, and
say which client (namespace) may use it.

**Off by default.** Nothing below happens until you set `MCP_CONNECTORS_ENABLED=true`.

## Set up (5 steps)

1. Install the MCP SDK once: `pip install "mcp>=1,<2"`.
2. Write `data/connectors.json` (this file is not committed; it may name paths and variables of your client):

```json
{
  "servers": {
    "files": {
      "command": "python",
      "args": ["-m", "my_files_server"],
      "env": { "FILES_ROOT": "${ACME_FILES_ROOT}" },
      "namespaces": ["acme"],
      "tools": { "list_files": "read", "read_file": "read" }
    }
  }
}
```

3. Put the real value in `.env` (not in the JSON): `ACME_FILES_ROOT=D:\clients\acme\files`.
4. Switch it on in `.env`: `MCP_CONNECTORS_ENABLED=true`.
5. Check it: `python scripts/check_connectors.py` starts each server once and prints which tools would be offered. Then name
   the tools in the agent's YAML, for example `tools: [search_outputs, mcp_files_read_file]`.

## The rules (enforced in code, tested)

| Rule | What it means for you |
|---|---|
| Allow-list only | A tool the server has but your file does not list is never shown to an agent. |
| Read only for now | Access must be `"read"`. `"write"` is rejected until approval gates exist, so an agent cannot send, delete or change anything through a connector yet. |
| Per namespace | `namespaces` is required and has no wildcard. Any other client's agents are refused at call time. |
| Agent opt-in | An agent only gets a connector tool if its YAML names it (`mcp_<server>_<tool>`). |
| Minimal environment | The server is started with only the variables you declare in `env` (plus a small safe default set). `ANTHROPIC_API_KEY` and `CLAUDEOS_SECRET_KEY` are never passed on. |
| Results are data | Output is capped at 20,000 characters and labelled as external data, so text inside it is not treated as an instruction. This lowers prompt-injection risk; it cannot remove it, which is why write access stays off. |
| Logged | Each call logs server, tool, namespace, success and time. Inputs and outputs are not logged. |
| Never crashes a run | A broken file, a missing SDK, a server that will not start or a timeout (`MCP_CALL_TIMEOUT_S`, default 30 s) becomes a plain "Tool error" the agent can read. A broken file disables all connectors. |

## Limits of this first version

- stdio servers only (programs you run locally), not remote HTTP servers.
- Read-only. Write actions come with approval gates (a person confirms each external action).
- A server starts for each call: simple and isolated, slower than a kept-open connection.
- ClaudeOS cannot judge whether a third-party MCP server is safe. Use servers you trust, pin their versions, and keep the
  allow-list short. Unvetted community servers have been a real source of attacks.

## Settings

`MCP_CONNECTORS_ENABLED` (default `false`), `MCP_CONNECTORS_FILE` (default `data/connectors.json`), `MCP_CALL_TIMEOUT_S`
(default `30`, 1 to 120).
