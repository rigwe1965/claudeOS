"""System tools — give agents access to internal FacykeOS data.

These tools let agents read outputs produced by other agents, search memory,
and query workspace data. This enables cross-agent workflows where one agent's
output becomes another agent's input.

Tools exposed to Claude:
  search_outputs     — find saved outputs by keyword/topic/agent
  get_output         — fetch full content of a specific output by ID
  get_recent_outputs — list the most recent outputs in this workspace
"""
from __future__ import annotations

import json
import logging

logger = logging.getLogger("claudeos.tools.system_tools")

# ── Claude API tool definitions ───────────────────────────────────────────────

TOOL_DEFINITIONS = [
    {
        "name": "search_outputs",
        "description": (
            "Search saved outputs from any agent in this workspace. "
            "Use this to find reports, research, analyses, or any content "
            "produced by other agents. Search by keyword, topic, or title. "
            "Returns output IDs — use get_output to retrieve full content."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keyword, topic, or phrase to search for in saved outputs.",
                },
                "agent_name": {
                    "type": "string",
                    "description": (
                        "Optional: filter by which agent produced the output. "
                        "E.g. 'research-agent', 'briefing-agent'."
                    ),
                },
                "limit": {
                    "type": "integer",
                    "description": "Max results to return (1–10). Default 5.",
                    "default": 5,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_output",
        "description": (
            "Fetch the complete content of a saved output by its ID. "
            "Use after search_outputs or get_recent_outputs to read the full text "
            "of a report, research output, or any saved agent result."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "output_id": {
                    "type": "string",
                    "description": "The output ID returned by search_outputs or get_recent_outputs.",
                },
            },
            "required": ["output_id"],
        },
    },
    {
        "name": "get_recent_outputs",
        "description": (
            "List the most recent outputs saved in this workspace. "
            "Use when you need to find what was recently produced without "
            "knowing the exact title. Optionally filter by agent name."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": "Number of recent outputs to list (1–10). Default 5.",
                    "default": 5,
                },
                "agent_name": {
                    "type": "string",
                    "description": "Optional: only show outputs from this agent.",
                },
            },
        },
    },
    {
        "name": "get_agent_runs",
        "description": (
            "Return a log of recent agent runs in this workspace — who ran what, when, "
            "what the user asked, token cost, and status. Use this to answer questions "
            "like 'what happened today', 'what agents ran this morning', or "
            "'what did the user ask recently'. Always call this before summarising "
            "workspace activity. Returns only completed runs."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "hours": {
                    "type": "integer",
                    "description": "Look back this many hours (1–168). Default 24.",
                    "default": 24,
                },
                "limit": {
                    "type": "integer",
                    "description": "Max runs to return (1–50). Default 20.",
                    "default": 20,
                },
                "agent_name": {
                    "type": "string",
                    "description": "Optional: filter to one specific agent.",
                },
            },
        },
    },
    {
        "name": "create_reminder",
        "description": (
            "Save a one-time reminder in THIS workspace. It is shown in the workspace Memory page and, when email "
            "is set up, emailed at the time with a calendar invite. Give either `when` (a date and time) or "
            "`in_minutes` (for 'in 2 hours'). Refuses a time in the past. Does not repeat."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "description": "What the person must do, in one sentence (max 300 characters)."},
                "when": {
                    "type": "string",
                    "description": "Local date and time as ISO 8601, e.g. 2026-12-04T15:00:00. May carry an offset; if not, `timezone` applies.",
                },
                "in_minutes": {"type": "integer", "description": "Alternative to `when`: minutes from now (1 to 525600)."},
                "timezone": {
                    "type": "string",
                    "description": "IANA zone for `when`, e.g. Europe/Berlin, Asia/Tokyo. Omit to use the workspace default.",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "validate_workflow",
        "description": (
            "Check a workflow YAML against what the FacykeOS engine really accepts (field names, agent names, "
            "schedule, placeholders, step order). Returns VALID or a list of problems to fix. Installs and runs nothing. "
            "Always call this on your YAML before you show it, and fix every problem it lists."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"yaml": {"type": "string", "description": "The complete workflow YAML text."}},
            "required": ["yaml"],
        },
    },
    {
        "name": "get_git_log",
        "description": (
            "Return recent git commits to the FacykeOS codebase — what code changes "
            "were made and when. Use this to answer 'what changed in the "
            "system', 'what was updated today', or 'what technical work was done'. "
            "Each entry shows the commit hash, message and timestamp."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "hours": {
                    "type": "integer",
                    "description": "Look back this many hours (1–168). Default 24.",
                    "default": 24,
                },
                "limit": {
                    "type": "integer",
                    "description": "Max commits to return (1–50). Default 20.",
                    "default": 20,
                },
            },
        },
    },
    {
        "name": "list_memory",
        "description": (
            "List the saved memory entries of THIS workspace (facts, decisions, preferences, reminders): "
            "client profile, projects, milestones, blockers. The memory shown to you automatically is only a "
            "short selection; call this to read the complete list before building a status card or summary. "
            "Optionally filter by category or a word in the key or value."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "category": {
                    "type": "string",
                    "description": "Optional: fact, decision, context, preference, reminder or insight.",
                },
                "query": {
                    "type": "string",
                    "description": "Optional: only entries whose key or value contains this text.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max entries to return (1–100). Default 50.",
                    "default": 50,
                },
                "offset": {
                    "type": "integer",
                    "description": "Skip this many entries (newest first) to read the next page when more exist. Default 0.",
                    "default": 0,
                },
                "details": {
                    "type": "boolean",
                    "description": "Also show each entry's id, confidence, created, updated and expiry. Needed to recommend merges or expiries by id.",
                    "default": False,
                },
            },
        },
    },
]

_TOOL_MAP = {t["name"]: t for t in TOOL_DEFINITIONS}


def get_definitions(tool_names: list[str]) -> list[dict]:
    return [_TOOL_MAP[n] for n in tool_names if n in _TOOL_MAP]


# ── Tool dispatcher ───────────────────────────────────────────────────────────

def call_tool(name: str, tool_input: dict, namespace: str = "global") -> str:
    """Execute a system tool. Namespace-scoped — agents only see their own workspace data."""
    try:
        if name == "search_outputs":
            return _search_outputs(
                query=tool_input.get("query", ""),
                namespace=namespace,
                agent_name=tool_input.get("agent_name", ""),
                limit=min(int(tool_input.get("limit", 5)), 10),
            )
        elif name == "get_output":
            return _get_output(
                output_id=tool_input.get("output_id", ""),
                namespace=namespace,
            )
        elif name == "get_recent_outputs":
            return _get_recent_outputs(
                namespace=namespace,
                limit=min(int(tool_input.get("limit", 5)), 10),
                agent_name=tool_input.get("agent_name", ""),
            )
        elif name == "get_agent_runs":
            return _get_agent_runs(
                namespace=namespace,
                hours=min(int(tool_input.get("hours", 24)), 168),
                limit=min(int(tool_input.get("limit", 20)), 50),
                agent_name=tool_input.get("agent_name", ""),
                exclude_run_id=tool_input.get("_exclude_run_id", ""),
            )
        elif name == "list_memory":
            return _list_memory(
                namespace=namespace,
                category=tool_input.get("category", ""),
                query=tool_input.get("query", ""),
                limit=min(max(int(tool_input.get("limit", 50)), 1), 100),
                details=bool(tool_input.get("details", False)),
                offset=max(int(tool_input.get("offset", 0)), 0),
            )
        elif name == "validate_workflow":
            from workflows.validate import report
            return report(str(tool_input.get("yaml", ""))[:20000])
        elif name == "create_reminder":
            return _create_reminder(
                namespace=namespace,
                action=str(tool_input.get("action", "")),
                when=str(tool_input.get("when", "") or ""),
                in_minutes=int(tool_input.get("in_minutes", 0) or 0),
                tz=str(tool_input.get("timezone", "") or ""),
            )
        elif name == "get_git_log":
            if not _git_log_allowed(namespace):
                return ("Git history is not shared with this workspace, so there are no system changes to report. "
                        "Write 'Nothing recorded' for that section.")
            return _get_git_log(
                hours=min(int(tool_input.get("hours", 24)), 168),
                limit=min(int(tool_input.get("limit", 20)), 50),
            )
        else:
            return f"Unknown system tool: {name}"
    except Exception as e:
        logger.warning("System tool %s failed: %s", name, e)
        return f"System tool error ({name}): {e}"


# ── Implementations ───────────────────────────────────────────────────────────

def _search_outputs(query: str, namespace: str, agent_name: str = "", limit: int = 5) -> str:
    from core.database import get_db

    if not query:
        return "Query is required for search_outputs."

    pattern = f"%{query}%"
    with get_db() as conn:
        if agent_name:
            rows = conn.execute(
                """SELECT o.id, o.title, o.content, o.created_at,
                          COALESCE(a.name, o.tags) as src_agent
                   FROM outputs o
                   LEFT JOIN agent_runs r ON r.id = o.agent_run_id
                   LEFT JOIN agents a ON a.id = r.agent_id
                   WHERE o.namespace = ? AND o.deleted_at IS NULL
                     AND LOWER(COALESCE(a.name,'')) LIKE LOWER(?)
                     AND (LOWER(o.title) LIKE LOWER(?) OR LOWER(o.content) LIKE LOWER(?))
                   ORDER BY o.created_at DESC LIMIT ?""",
                (namespace, f"%{agent_name}%", pattern, pattern, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT o.id, o.title, o.content, o.created_at,
                          COALESCE(a.name, '') as src_agent
                   FROM outputs o
                   LEFT JOIN agent_runs r ON r.id = o.agent_run_id
                   LEFT JOIN agents a ON a.id = r.agent_id
                   WHERE o.namespace = ? AND o.deleted_at IS NULL
                     AND (LOWER(o.title) LIKE LOWER(?) OR LOWER(o.content) LIKE LOWER(?))
                   ORDER BY o.created_at DESC LIMIT ?""",
                (namespace, pattern, pattern, limit),
            ).fetchall()

    if not rows:
        # Try broader match — maybe query terms are too specific
        with get_db() as conn:
            rows = conn.execute(
                """SELECT o.id, o.title, o.content, o.created_at,
                          COALESCE(a.name, '') as src_agent
                   FROM outputs o
                   LEFT JOIN agent_runs r ON r.id = o.agent_run_id
                   LEFT JOIN agents a ON a.id = r.agent_id
                   WHERE o.namespace = ? AND o.deleted_at IS NULL
                   ORDER BY o.created_at DESC LIMIT ?""",
                (namespace, limit),
            ).fetchall()
        if not rows:
            return (
                f"No outputs found in workspace '{namespace}'. "
                "No agent outputs have been saved yet — run an agent with save_output=true first."
            )
        # Return recent ones with a note
        note = f"No outputs matched '{query}'. Showing {len(rows)} most recent outputs instead:\n\n"
        return note + _format_output_list(rows)

    return f"Found {len(rows)} output(s) matching '{query}':\n\n" + _format_output_list(rows)


def _get_output(output_id: str, namespace: str) -> str:
    from core.database import get_db

    if not output_id:
        return "output_id is required."

    with get_db() as conn:
        row = conn.execute(
            """SELECT o.id, o.title, o.content, o.created_at, o.tags,
                      COALESCE(a.name, '') as src_agent
               FROM outputs o
               LEFT JOIN agent_runs r ON r.id = o.agent_run_id
               LEFT JOIN agents a ON a.id = r.agent_id
               WHERE o.id = ? AND o.namespace = ? AND o.deleted_at IS NULL""",
            (output_id, namespace),
        ).fetchone()

    if not row:
        return f"Output '{output_id}' not found. Use search_outputs or get_recent_outputs to find valid IDs."

    tags = []
    if row["tags"]:
        try:
            tags = json.loads(row["tags"])
        except Exception:
            pass

    return "\n".join([
        f"# {row['title']}",
        f"**Produced by:** {row['src_agent'] or 'unknown agent'}",
        f"**Saved:** {(row['created_at'] or '')[:16]}",
        f"**ID:** {row['id']}",
        "---",
        row["content"] or "(empty content)",
    ])


def _get_recent_outputs(namespace: str, limit: int = 5, agent_name: str = "") -> str:
    from core.database import get_db

    with get_db() as conn:
        if agent_name:
            rows = conn.execute(
                """SELECT o.id, o.title, o.content, o.created_at,
                          COALESCE(a.name, '') as src_agent
                   FROM outputs o
                   LEFT JOIN agent_runs r ON r.id = o.agent_run_id
                   LEFT JOIN agents a ON a.id = r.agent_id
                   WHERE o.namespace = ? AND o.deleted_at IS NULL
                     AND LOWER(COALESCE(a.name,'')) LIKE LOWER(?)
                   ORDER BY o.created_at DESC LIMIT ?""",
                (namespace, f"%{agent_name}%", limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT o.id, o.title, o.content, o.created_at,
                          COALESCE(a.name, '') as src_agent
                   FROM outputs o
                   LEFT JOIN agent_runs r ON r.id = o.agent_run_id
                   LEFT JOIN agents a ON a.id = r.agent_id
                   WHERE o.namespace = ? AND o.deleted_at IS NULL
                   ORDER BY o.created_at DESC LIMIT ?""",
                (namespace, limit),
            ).fetchall()

    if not rows:
        return (
            f"No outputs found in workspace '{namespace}'. "
            "Run an agent first and save_output will store results here."
        )

    return f"{len(rows)} most recent output(s) in this workspace:\n\n" + _format_output_list(rows)


def _get_agent_runs(namespace: str, hours: int = 24, limit: int = 20, agent_name: str = "", exclude_run_id: str = "") -> str:
    """Run log for one workspace. `exclude_run_id` hides the run that is asking (a briefing should not list itself)."""
    from core.database import get_db

    with get_db() as conn:
        if agent_name:
            rows = conn.execute(
                """SELECT r.id, a.display_name, a.name, r.status,
                          r.tokens_in, r.tokens_out, r.duration_ms,
                          r.created_at, r.completed_at, r.input, r.error, r.eval_score,
                          CASE WHEN json_valid(r.output) THEN json_extract(r.output, '$.stop_reason') END AS stop_reason
                   FROM agent_runs r
                   LEFT JOIN agents a ON a.id = r.agent_id
                   WHERE r.namespace = ?
                     AND LOWER(COALESCE(a.name,'')) LIKE LOWER(?)
                     AND r.deleted_at IS NULL AND r.id != ?
                     AND r.created_at >= datetime('now', ? || ' hours')
                   ORDER BY r.created_at DESC LIMIT ?""",
                (namespace, f"%{agent_name}%", exclude_run_id, f"-{hours}", limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """SELECT r.id, a.display_name, a.name, r.status,
                          r.tokens_in, r.tokens_out, r.duration_ms,
                          r.created_at, r.completed_at, r.input, r.error, r.eval_score,
                          CASE WHEN json_valid(r.output) THEN json_extract(r.output, '$.stop_reason') END AS stop_reason
                   FROM agent_runs r
                   LEFT JOIN agents a ON a.id = r.agent_id
                   WHERE r.namespace = ?
                     AND r.deleted_at IS NULL AND r.id != ?
                     AND r.created_at >= datetime('now', ? || ' hours')
                   ORDER BY r.created_at DESC LIMIT ?""",
                (namespace, exclude_run_id, f"-{hours}", limit),
            ).fetchall()

    if not rows:
        return f"No agent runs found in the last {hours}h for workspace '{namespace}'."

    lines = [f"## Agent runs — last {hours}h ({len(rows)} found)\n"]
    by_status: dict[str, int] = {}
    by_agent: dict[str, int] = {}
    for r in rows:
        by_status[r["status"] or "unknown"] = by_status.get(r["status"] or "unknown", 0) + 1
        label = r["display_name"] or r["name"] or "unknown-agent"
        by_agent[label] = by_agent.get(label, 0) + 1
    lines.append("Summary: " + ", ".join(f"{n} {s}" for s, n in sorted(by_status.items(), key=lambda x: -x[1]))
                 + "; by agent: " + ", ".join(f"{a} x{n}" for a, n in sorted(by_agent.items(), key=lambda x: -x[1]))
                 + f"; tokens {sum(r['tokens_in'] or 0 for r in rows)} in / {sum(r['tokens_out'] or 0 for r in rows)} out."
                 + (f" Only the newest {len(rows)} are listed; older runs exist." if len(rows) >= limit else "") + "\n")
    for r in rows:
        # Extract user prompt from input JSON
        prompt_preview = ""
        try:
            inp = json.loads(r["input"] or "{}")
            prompt_preview = (inp.get("prompt") or "")[:120]
        except Exception:
            pass

        agent_label = r["display_name"] or r["name"] or "unknown-agent"
        ts = (r["created_at"] or "")[:16]
        duration = f"{r['duration_ms']}ms" if r["duration_ms"] else "—"
        tokens = f"{r['tokens_in'] or 0}in + {r['tokens_out'] or 0}out"
        status = r["status"] or "unknown"

        extra = f", run {str(r['id'])[:8]}"
        if r["eval_score"] is not None:
            extra += f", score {r['eval_score']}"
        if r["stop_reason"] == "max_tokens":
            extra += ", CUT OFF at the token limit"
        lines.append(f"**[{ts}] {agent_label}** — {status} ({duration}, {tokens}{extra})")
        if prompt_preview:
            lines.append(f"  User asked: \"{prompt_preview}{'...' if len(prompt_preview)==120 else ''}\"")
        if r["error"]:
            lines.append(f"  Error: {r['error'][:100]}")
        lines.append("")

    return "\n".join(lines)


def _create_reminder(namespace: str, action: str, when: str = "", in_minutes: int = 0, tz: str = "") -> str:
    """Save a one-time reminder entry in one workspace. The reminder job emails it at `expires_at`."""
    import re
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo

    from core.config import get_settings
    from memory import store
    from memory.schemas import MemoryEntryCreate

    action = " ".join((action or "").split())
    if not action:
        return "Not saved: say what the reminder is for."
    if len(action) > 300:
        return "Not saved: the reminder text is longer than 300 characters. Shorten it."
    if bool(when) == bool(in_minutes):
        return "Not saved: give exactly one of `when` or `in_minutes`."

    settings = get_settings()
    zone_name = (tz or settings.SCHEDULER_TIMEZONE or "UTC").strip()
    try:
        zone = ZoneInfo(zone_name)
    except Exception:
        return f"Not saved: '{zone_name}' is not a known time zone name (use names like Europe/Berlin or Asia/Tokyo)."

    now = datetime.now(timezone.utc)
    if in_minutes:
        if not 1 <= int(in_minutes) <= 525600:
            return "Not saved: in_minutes must be between 1 and 525600 (one year)."
        fire = now + timedelta(minutes=int(in_minutes))
    else:
        try:
            parsed = datetime.fromisoformat(when.strip().replace("Z", "+00:00"))
        except ValueError:
            return f"Not saved: '{when}' is not a date and time. Use a form like 2026-12-04T15:00:00."
        fire = (parsed if parsed.tzinfo else parsed.replace(tzinfo=zone)).astimezone(timezone.utc)
    if fire <= now:
        local_now = now.astimezone(zone).strftime("%Y-%m-%d %H:%M")
        return f"Not saved: that time is already in the past (it is now {local_now} in {zone_name}). Ask the person for a future time."
    if fire > now + timedelta(days=730):
        return "Not saved: that is more than two years away. Ask the person to confirm the date."

    local = fire.astimezone(zone)
    shown = f"{local:%A %d %B %Y, %H:%M} ({zone_name}; {fire:%Y-%m-%d %H:%M} UTC)"
    slug = re.sub(r"[^a-z0-9]+", "-", action.lower()).strip("-")[:40] or "reminder"
    key = f"reminder.{slug}.{fire:%Y%m%d%H%M}"
    confirmation = f"Reminder: {action} (due {shown})"
    store.write(MemoryEntryCreate(
        namespace=namespace, category="reminder", key=key, source="agent",
        value=json.dumps({"action": action, "confirmation": confirmation}),
        tags=["reminder"], expires_at=fire,
    ))
    emailed = all([settings.SMTP_HOST, settings.SMTP_USER, settings.SMTP_PASSWORD, settings.NOTIFY_EMAIL])
    how = ("It will be emailed with a calendar invite at that time." if emailed else
           "Email is not set up on this install, so no email will be sent; it stays in the workspace Memory page.")
    return f"Saved in workspace '{namespace}': {action} on {shown}. {how}"


def _list_memory(namespace: str, category: str = "", query: str = "", limit: int = 50, details: bool = False, offset: int = 0) -> str:
    """Every saved memory entry of one workspace (never another workspace's, never global's)."""
    from memory import store

    q = (query or "").strip().lower()
    # Expired entries are normally invisible; a curator (details mode) must see them to recommend clearing them.
    entries = store.list_entries(namespace=namespace, category=(category or None), limit=500, include_expired=details)
    # Activity logs are the agents' own past outputs saved as memory (key "activity_log:..."). They are a trail,
    # not facts about the client, and feeding an agent its own earlier answers would repeat its mistakes.
    entries = [e for e in entries if not e.key.startswith("activity_log:")]
    if q:
        entries = [e for e in entries if q in e.key.lower() or q in e.value.lower()]
    if not entries:
        return f"No memory entries found in workspace '{namespace}'" + (f" matching '{query}'." if q else ".")
    shown = entries[offset:offset + limit]
    if not shown:
        return f"No more entries: workspace '{namespace}' has {len(entries)} entries and offset {offset} is past the end."
    more = len(entries) - (offset + len(shown))
    count = f"{len(shown)} of {len(entries)} entries" if offset == 0 else f"entries {offset + 1}-{offset + len(shown)} of {len(entries)}"
    lines = [f"## Memory of workspace '{namespace}': {count}"
             + (f" (newest first; {more} more: call again with offset={offset + len(shown)}, or narrow with category or query)" if more > 0 else "") + "\n"]
    for e in shown:
        value = e.value if len(e.value) <= 600 else e.value[:600] + " ...[cut]"
        if details:
            exp = f"{e.expires_at:%Y-%m-%d}" if e.expires_at else "never"
            lines.append(f"- [{e.category}] {e.key} | id={e.id} | confidence={e.confidence:.2f} | created={e.created_at:%Y-%m-%d} "
                         f"| updated={e.updated_at:%Y-%m-%d} | expires={exp}: {value}")
        else:
            lines.append(f"- [{e.category}] {e.key} (saved {e.updated_at:%Y-%m-%d}): {value}")
    return "\n".join(lines)


def _git_log_allowed(namespace: str) -> bool:
    """The install's git history is only for the workspaces named in GIT_LOG_NAMESPACES (default: global)."""
    try:
        from core.config import get_settings
        allowed = {n.strip() for n in (get_settings().GIT_LOG_NAMESPACES or "").split(",") if n.strip()}
    except Exception:
        allowed = {"global"}
    return namespace in allowed


def _get_git_log(hours: int = 24, limit: int = 20) -> str:
    import subprocess, shutil
    from pathlib import Path

    # Find repo root — walk up from this file
    repo_root = Path(__file__).resolve()
    for _ in range(6):
        if (repo_root / ".git").exists():
            break
        repo_root = repo_root.parent
    else:
        return "Git repository not found — cannot retrieve commit history."

    if not shutil.which("git"):
        return "git not found on PATH — cannot retrieve commit history."

    try:
        since = f"{hours} hours ago"
        result = subprocess.run(
            ["git", "log", f"--since={since}", f"--max-count={limit}",
             "--pretty=format:%h|%ai|%s"],
            cwd=str(repo_root),
            capture_output=True, text=True, timeout=10,
        )
        raw = result.stdout.strip()
        if not raw:
            return f"No git commits in the last {hours}h."

        lines = [f"## Git commits — last {hours}h\n"]
        for line in raw.splitlines():
            parts = line.split("|", 2)  # author names are deliberately not collected
            if len(parts) == 3:
                sha, ts, msg = parts
                lines.append(f"**{ts[:16]}** `{sha}` — {msg}")
            else:
                lines.append(line)

        return "\n".join(lines)
    except subprocess.TimeoutExpired:
        return "git log timed out."
    except Exception as e:
        return f"git log error: {e}"


def _format_output_list(rows) -> str:
    lines = []
    for r in rows:
        content_preview = (r["content"] or "").replace("\n", " ")[:250]
        lines.append(f"**ID:** `{r['id']}`")
        lines.append(f"**Title:** {r['title']}")
        lines.append(f"**Agent:** {r['src_agent'] or 'unknown'}")
        lines.append(f"**Date:** {(r['created_at'] or '')[:16]}")
        lines.append(f"**Preview:** {content_preview}...")
        lines.append("")
    lines.append("Call `get_output(output_id)` with the ID above to retrieve full content.")
    return "\n".join(lines)
