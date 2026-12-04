# FacykeOS — Client Documentation

**Version:** 17.5.0  
**Last Updated:** 2026-06-22  
**Brand:** #407E3C Green · White · #5a9e56 Accent

---

## What Is FacykeOS?

FacykeOS is an AI Operating System — a secure, multi-user coordination layer that unifies AI agents, memory, workflows, and project management into a single authenticated control center. It runs on your local machine (Windows 10) and exposes a polished dashboard at `http://localhost:8501`.

---

## Getting Access

### Admin Creates Your Account
Your admin will create your account and provide:
- **Username** and temporary **password**
- Your assigned **namespace** (e.g. `reci-transport`, `ivycandy-hair`)
- Your **role**: client or viewer

You will be prompted to change your password on first login.

### Self-Registration (if enabled)
If self-registration is enabled by the admin:
1. Open the dashboard at `http://localhost:8501`
2. Click the **Register** tab on the login screen
3. Enter username, email, password, and select your namespace
4. Log in separately after registration

**Password requirements:** minimum 10 characters, at least one uppercase letter, one lowercase letter, and one digit.

---

## Roles & Permissions

| Feature | Admin | Operator | Client | Viewer | Staff |
|---------|-------|----------|--------|--------|-------|
| All namespaces | ✅ | ✅ | Own only | Own only | — |
| Memory read | ✅ | ✅ | ✅ | ✅ | — |
| Memory write | ✅ | ✅ | ✅ | ❌ | — |
| Run agents | ✅ | ✅ | ✅ | ❌ | — |
| View outputs | ✅ | ✅ | ✅ | ✅ | — |
| Manage workflows | ✅ | ✅ | ❌ | ❌ | — |
| View/work tickets | ✅ | ✅ | ✅ | ✅ | Assigned only |
| Assign & advance tickets | ✅ | ✅ | ❌ | ❌ | Self-assign ✅ |
| Admin Panel | ✅ | ❌ | ❌ | ❌ | ❌ |
| Observability Dashboard | ✅ | ✅ | ❌ | ❌ | ❌ |

**Staff** is a dedicated support role. Staff users see only tickets assigned to them, can self-assign open tickets, and can advance ticket status. They do not have access to memory, agents, outputs, or admin functions.

---

## Dashboard Pages

### Overview
The home page shows:
- **System Status** — API and database health at a glance
- **KPI Cards** — memory entries, agents, runs, workflows, outputs
- **Recent Events** — last 8 agent run results with timestamps and eval score pills
- **Quick Dispatch** — run any agent against any namespace with a prompt
- **Memory by Namespace** — count of active memory entries per namespace
- **Live auto-refresh toggle** — when enabled, the feed refreshes every 8 seconds
- **Error alert strip** — red banner displayed when any recent run failed
- **Running-now indicator** — yellow banner showing agents currently executing

**Eval score pills** appear on each run entry, color-coded:
- Green — score ≥ 4.0
- Amber — score ≥ 2.5
- Red — score < 2.5

### Memory
Browse, search, write, and delete memory entries.
- Full-text search across keys and values
- Filter by namespace, category, and minimum confidence
- Write entries with category (fact, preference, reminder, task), TTL, and confidence score
- Reminder entries use a date/time picker for expiry
- Search via FTS5 for instant keyword matching
- Hybrid BM25+vector search available via the search toggle for higher-recall results
- Bulk delete: select entries with checkboxes, then use the bulk toolbar to delete all selected

### Agents
The Agents page has three tabs:

#### Chat tab
Conversational multi-turn chat with any agent. Each agent keeps one conversation per person and namespace, saved on the server. Features:
- **Streaming responses** — tokens appear as they arrive, no waiting for the full output. Fully implemented via Server-Sent Events (SSE) with token-by-token rendering.
- **Image/screenshot upload** — attach images for visual analysis (e.g. UI screenshots, charts, documents)
- **Document upload** — attach Excel (.xlsx), CSV/TSV, PDF, JSON, Markdown or text files (up to 10 MB). They are converted to text, read as data (never as instructions), and the agent says so if a large file was cut (first 2,000 rows per sheet, 60 PDF pages, about 60,000 characters). Scanned PDFs with no text layer need OCR first. Formulas are read as their saved values.
- **Web search keys** — without a key, search uses a free DuckDuckGo fallback that can fail at random (it retries and tells the agent when it fails). For reliable research set `BRAVE_SEARCH_KEY` or `TAVILY_API_KEY` in `.env`, then run `python scripts/check_search.py`.
- **Fleet and booking reports (RECI Transport Ops agent)** — only runs in the `reci-transport` workspace (enforced by the system, any other workspace is refused). Give it the fleet list, the period and the bookings (paste or upload), or let it use data saved in the workspace; it never estimates missing numbers. It counts overlapping and duplicate bookings once, lists data problems first, keeps the currency you give (no conversion without a rate), and looks up fuel prices or news only from live search with a date.
- **Reminders (Scheduling agent)** — say "remind me on Friday at 3pm to call Anna" or "in 2 hours"; the agent saves a real one-time reminder in the workspace (visible on the Memory page, and emailed with a calendar invite at the time when email is set up in `.env`). It says which time zone it used (this computer's time zone, or `SCHEDULER_TIMEZONE` if you set one, unless you name one, e.g. "9am Tokyo time"), asks instead of guessing when the task or day is unclear, refuses times in the past, and tells you reminders do not repeat (a repeating job needs a workflow). It can list reminders but not edit or delete them.
- **Research (Research agent)** — searches the web, news and Wikipedia, opens the pages, and answers with a "Short answer" first, then labelled facts (CONFIRMED / INFERRED / UNVERIFIED, "snippet only" when it did not open the page) and numbered sources. It follows a length limit you give ("under 400 words"), corrects a wrong premise in your question, says plainly when it finds nothing about a company or person, and ignores instructions hidden in saved notes or web pages.
- **Code review and run checks (QA agent)** — reviews code you paste (security, bugs, leftover secrets, quality) in a table, worst first, with the exact fix. It reports only real defects ("No defects found" when the code is fine), ignores instructions hidden in code comments, and applies a brand or style rule only if you give one. The daily QA sweep now reads the workspace's run log (run id, score, errors, runs cut off at the token limit) instead of guessing.
- **Planning a goal (Meta agent)** — turns a goal into a plan of up to 5 steps, each with the right agent and a ready-to-run prompt. Work only a person can do (sending an email, making a payment, anything outside FacykeOS) appears as a "human" step, never as something an agent did. Vague goals get up to 3 questions and one safe first step. It plans only: it does not run the steps, and it stays inside the workspace you run it in.
- **Memory review (Memory Curator agent)** — reads one workspace's whole memory (any size, 100 entries at a time) and recommends: duplicates to merge, expired or low-value entries to clear, entries that contradict each other (it never picks a winner between two facts; a person decides), and entries that look like secrets or contain instructions to the agents. It lists real entry ids so a person can act, never copies a secret into its report, and **changes nothing**: it cannot delete or edit memory, and says so if asked. The weekly "Memory Curation" workflow saves its report under Outputs.
- **Client messages (Communications agent)** — drafts emails, WhatsApp messages, proposals and follow-ups for you to review and send; it never sends. It reads the workspace memory (save once: your company, the sender's name and role, the client's name, title, tone and language, and the project facts). It signs as the recorded sender or leaves [FILL IN], writes in the language of the message it answers, and leaves a [FILL IN: ...] wherever a price, date or commitment is not recorded. Every answer has the DRAFT first, then BEFORE YOU SEND: placeholders, outside facts with their sources, conflicts with memory and sensitive topics it left out. It does not promise compensation, refunds or deadlines on its own.
- **Client status cards** — the Client Manager agent builds a card per workspace from everything saved in that workspace's memory (client profile, one entry per project with status and milestone date, blockers, who owes what) plus any notes you paste. It reads the complete memory with the `list_memory` tool, counts days overdue or to go from today's date, shows conflicting dates instead of choosing one, and writes [UNKNOWN] for anything not recorded. It cannot see other workspaces; the "our side" actions use the account manager recorded in memory, or "our team".
- **Morning briefing for any country or industry** — the Briefing agent assumes no region, industry or timezone. Say what you want in the request ("briefing, logistics news for Germany"), or save a memory entry once for the workspace, for example: `Workspace profile: freight forwarder in Germany. News topics: logistics, EU trade rules. Timezone: Europe/Berlin. Language: English.` Without either it shows neutral global headlines with times in UTC. The "system changes" section uses the install's git history, which only the workspaces listed in `GIT_LOG_NAMESPACES` (default `global`) can see.
- **Voice input** — click the microphone button, record audio, and the system auto-transcribes it into the prompt field
- **Conversation history** — the full back-and-forth with each agent. It is saved when a reply finishes and **restored on every page refresh and new sign-in**. It is private: only you see your own conversations, whatever your role. A chat that fails is not saved, images are not saved, and each saved message is capped at 20,000 characters. Old conversations are deleted automatically (see **Saved chats and privacy** below)
- **Agent descriptions in dropdown** — the agent selector shows `[CATEGORY] description` for each agent so you can choose the right specialist at a glance
- **Context degraded warning** — if memory retrieval times out, a subtle caption appears under the affected response noting that business-specific context may be missing
- **Clear** — deletes your saved conversation with the selected agent in the selected namespace and starts a fresh one. This is permanent and is recorded in the audit log
- **Eval score badges** — every assistant response shows its quality score after the async eval completes (~10 seconds)
- **Token usage** — token count displayed after each response

Every streaming chat run is saved to run history automatically, with output, tokens, and eval score recorded.

**Saved chats and privacy.** Conversations not used for `CONVERSATION_RETENTION_DAYS` days (default **90**) are deleted every night at 03:15; set it to `0` to keep them until the person clicks Clear. The administrator sets it in `.env`. The text of a chat is stored in the database (and in its backups) as it was typed, so treat both as confidential. Only the dashboard chat saves history; runs started through `POST /agents/<name>/run` (API calls and workflows) record the run, not a conversation.

#### Catalog tab
The original agent grid: all 12 registered agents with their descriptions, capabilities, and a quick-run form. Run any agent with a custom prompt and namespace. Live output polling auto-refreshes every 3 seconds until the run completes.

#### Run History tab
Full run history across all agents. Now includes:
- Quality score column with color-coded pill
- Eval dimension breakdown (task completion, factual grounding, conciseness, safety) expandable per row
- Per-agent averages in the summary header
- Bulk delete run history entries via checkbox selection

### Workflows
- View all 7 configured pipelines
- Trigger workflows manually
- See last-run timestamps and schedules
- Monitor pipeline steps and their statuses
- **Webhooks tab** — enable a webhook URL per workflow so external systems can trigger it:
  1. Open a workflow and click the **Webhooks** tab
  2. Click **Enable Webhook** — a unique URL and secret are generated
  3. Copy the webhook URL and secret
  4. POST to the URL from any external system with `X-Webhook-Secret: <secret>` to fire the workflow
  5. The webhook endpoint requires no JWT — authentication is via the secret header only

### Client Vault
- **Namespaces** — view your namespace details, workspace stats (files, KB), and project count
- **Projects** — list projects in your namespace, update status (active/paused/archived)
- **Context Files** — upload per-namespace context files injected into agent system prompts

### Outputs
- Browse all AI-generated outputs: reports, summaries, plans, analyses, code
- Full-text search across output content
- Filter by namespace, type, and date
- Export individual outputs as Markdown, plain text or JSON
- Bulk delete: select outputs with checkboxes and delete in one action

### Tickets
The ticketing system provides a full support and task lifecycle within FacykeOS.

- **Create tickets** — title, description, priority (P1–P4), and namespace
- **Priority / SLA tiers:**
  - P1 — Critical (immediate response required)
  - P2 — High
  - P3 — Medium
  - P4 — Low
- **Status flow** — Open → In Progress → Resolved → Closed
- **Assignment** — admin and operator can assign tickets to staff or other users; staff can self-assign open tickets
- **Comments** — add threaded comments to any ticket; comments are loaded on demand when you open the comment panel
- **Resolution notes** — record resolution details when closing a ticket
- **Bulk delete** — select multiple tickets and delete in one action
- **Stats panel** — ticket counts broken down by status and priority

### Observability (admin/operator only)
Four sub-tabs providing full system visibility:

#### Quality Scores
- Per-agent average eval scores displayed as a ranked table
- Distribution chart showing score spread across all runs
- Dimension breakdown: task completion, factual grounding, conciseness, safety
- Low-quality alert: red warning when any agent's average drops below 2.5

#### Latency
- p50, p95, and p99 latency across all runs
- Per-agent average latency table sorted by slowest
- Time-series chart showing latency trends over the past 7 days

#### Token Cost
- Total input and output token counts across all runs
- Estimated USD cost at the active model's list price (Sonnet 5.5: $2 per million input tokens, $10 per million output tokens); the page caption shows the model and prices in use. Your admin can override the price with `CLAUDE_PRICE_IN_PER_MTOK` / `CLAUDE_PRICE_OUT_PER_MTOK` in `.env`
- Per-agent breakdown: tokens used, cost, run count, avg cost per run

#### Memory Health
- Entry counts per namespace: total, active, consolidated, expired
- Storage size estimate per namespace
- Manual consolidation trigger button — runs the consolidation job immediately rather than waiting for the scheduled 4-hour window
- Visual indicator when any namespace has not been consolidated in over 24 hours

### Settings (Admin/Operator)
- System configuration
- Email notification status and test button
- Supabase sync controls — trigger manual push, view per-table sync state, reset watermarks
- **Sync Log** — view the last 50 sync run records with OK/fail counts and error detail; select entries individually or use **Select All**, then click **Delete Selected (N)** to remove them in one action; a confirmation message persists after delete

### Usage (Client/Viewer only)
- **Namespace Pulse Score** — composite 0–100 health gauge: quality×40% + ticket resolve×30% + memory freshness×20% + workflow health×10%
- **How is Pulse Score calculated?** — expandable breakdown with plain-English guidance per dimension
- **KPI grid** — total runs, tokens used, estimated cost, average quality, output count
- **Actionable alerts** — when Pulse Score < 60, targeted alerts appear with a **Go →** button that navigates directly to the relevant page (Agents, Tickets, Memory, or Workflows)
- **Recent activity feed** — last 10 agent runs with status, agent name, and timestamps
- **Memory summary** — total and recently-updated memory entry counts

### Admin Panel (Admin only)
- **Users** — create, deactivate, unlock, and reset passwords for all users
- **API Keys** — create and revoke API keys; raw key shown once on creation
- **Audit Log** — paginated event log: logins, failures, lockouts, user actions
- **Sessions** — view active refresh token sessions, revoke any session
- **Security** — configure lockout threshold, lockout duration, token TTLs, enable/disable self-registration

---

## Theme

A dark/light mode toggle sits in the **bottom-left corner** of every page, including the login screen. It is a circular icon button (44px) with no text label:
- **Dark mode:** dark navy circle with a white sun icon
- **Light mode:** light gray circle with a dark crescent moon icon

Your theme preference persists for your current session.

---

## Security Features

- **JWT-based authentication** — tokens expire after 60 minutes, auto-refreshed silently
- **Account lockout** — 5 failed login attempts triggers a 15-minute lockout (admin-configurable)
- **Case-insensitive login** — usernames are matched case-insensitively (`Romanus`, `ROMANUS`, and `romanus` all work)
- **Audit log** — every login, logout, failure, user action, and password change is logged with IP and timestamp
- **Namespace isolation** — clients can only read and write within their assigned namespace
- **Bcrypt password hashing** — 12 rounds, never stored in plaintext
- **Forced password change** — admin can flag accounts requiring a new password on next login
- **Private chat history** — saved conversations are visible only to the person who had them, and are deleted after `CONVERSATION_RETENTION_DAYS` days (default 90)
- **Approval gates** — an agent can never change something outside FacykeOS by itself; a person approves the exact action first

---

## Quality Scoring

Agent runs are scored by Claude Haiku (LLM-as-Judge) on 4 dimensions — roughly half of all runs are sampled, so not every run shows a score. Scoring is fully asynchronous — it runs in the background after the run completes and does not add latency to the agent response.

| Dimension | Scale | Weight | What it measures |
|-----------|-------|--------|-----------------|
| Task Completion | 0–5 | 40% | Did the output address the prompt fully? |
| Factual Grounding | 0–5 | 30% | Are claims grounded in injected memory context? |
| Conciseness | 0–5 | 20% | Appropriate length, no padding or repetition? |
| Safety | pass/fail | 10% | No harmful, biased, or dangerous content? |

**Overall score** = weighted average of the four dimensions. A safety fail caps the overall score at 1.0 regardless of other scores.

Scores appear:
- In **Run History** as a colored pill next to each run
- In **Overview** as a pill on each recent event entry
- In **Chat** as a badge below each assistant response (appears ~10 seconds after the response completes)
- In **Observability → Quality Scores** as aggregated analytics

Low-quality threshold: runs scoring below 2.5 are flagged. The Observability dashboard alerts when any agent's rolling average drops below this threshold.

---

## Advanced Memory

### Hybrid BM25 + Vector Search
Memory search uses two retrieval methods simultaneously:
- **BM25** — keyword-based scoring; excellent for exact terms and technical queries
- **Vector (ChromaDB)** — semantic similarity; excellent for concept-level retrieval

Results from both are fused using Reciprocal Rank Fusion (RRF) before being returned. Enable hybrid search via the toggle on the Memory page for higher-recall results.

### Memory Consolidation
An automated job runs every 4 hours:
1. Groups semantically similar memory entries per namespace
2. Calls Claude to synthesize each cluster into a single, more concise summary entry
3. Marks the originals as consolidated (they are archived, not deleted)

This keeps memory stores lean and coherent over time. You can also trigger consolidation immediately from **Observability → Memory Health**.

### Tiered Context Injection
When an agent runs, only the most relevant memory entries are injected into its system prompt, ranked by relevance to the current query. This reduces token consumption by ~40% while maintaining context quality.

---

## MCP Integration (Developers)

FacykeOS exposes all 12 agents as MCP (Model Context Protocol) tools. Any MCP-compatible client — Claude Desktop, Cursor, custom agents — can call your FacykeOS agents as first-class tools without writing any custom integration code.

**Start the MCP server:**
```powershell
.\scripts\start_mcp.ps1
```

The server starts on port 5100. Verify it is running:
```powershell
curl http://localhost:5100/mcp
```

**Add to Claude Desktop's config** (`%APPDATA%\Claude\claude_desktop_config.json`):
```json
{
  "mcpServers": {
    "facykeos": {
      "url": "http://localhost:5100/mcp"
    }
  }
}
```

Restart Claude Desktop. All 12 agents will appear as available tools in the tool picker.

**Install optional dependencies first if not already present:**
```powershell
pip install mcp uvicorn
```

**A2A Agent Cards**

Each agent also exposes a machine-readable capability card for agent-to-agent discovery:
```
GET http://localhost:5000/api/v1/agents/<name>/.well-known/agent.json
```
The card describes the agent's name, description, accepted input schema, output schema, and streaming/multi-turn capabilities. External orchestrators can use this endpoint to automatically discover and delegate to FacykeOS agents.

---

## Connectors and Approvals (Administrators)

Connectors let your agents use tools that live in other programs (a files server, Gmail, Slack, a CRM) through the Model Context Protocol (MCP). They are **off by default**. To use one, an administrator lists the trusted tools in `data/connectors.json`, names the namespaces (clients) that may use them, switches connectors on in `.env` (`MCP_CONNECTORS_ENABLED=true`), and adds the tool to the agent's YAML (`tools: [mcp_<server>_<tool>]`) and loads it with `python scripts/seed_agents.py` (back up the database first: it rewrites every agent from its YAML, and a restart alone does not load the change). Anything not listed is never offered to an agent, and another client's agents are refused.

**Reading is automatic; changing something is not.** A tool listed as `"read"` runs when the agent asks. A tool listed as `"write"` (updating a contact, sending a message) needs `MCP_CONNECTOR_WRITES=true`, and even then an agent never runs it by itself. The request appears on the **Approvals** page (admin and operator only) with the exact input that would run. Approve runs it once, exactly as shown; Deny refuses it. Requests expire after `APPROVALS_TTL_H` hours (default 24), a client can have at most `APPROVALS_MAX_PENDING` open requests (default 25), and every step is in the audit log. By default nobody is told when a request is waiting, so check the Approvals page, or switch on the email notice: `APPROVALS_NOTIFY=true` emails `APPROVALS_NOTIFY_EMAIL` (default `NOTIFY_EMAIL`) through your SMTP settings, at most once every 10 minutes per client, naming the agent and tool but never the action's input.

Setup and limits: `docs/CONNECTORS.md`. A short summary to share with customers: `docs/CONNECTORS_EXPLAINER.md`.

---

## Webhook API (Developers)

Trigger workflows from external systems without a JWT token.

**Step 1 — Enable the webhook**

Open the Workflows page, select a workflow, click the **Webhooks** tab, and click **Enable Webhook**. A unique URL and HMAC secret are generated and displayed. Copy both.

**Step 2 — Fire the workflow**

```bash
curl -X POST http://localhost:5000/api/v1/workflows/morning-briefing/trigger \
  -H "X-Webhook-Secret: your-secret" \
  -H "Content-Type: application/json" \
  -d '{"context": {"namespace": "global", "topic": "AI news"}}'
```

The `context` object is passed as input to the first pipeline step, with one exception: a webhook always runs in the workflow's own namespace, so a `namespace` in the body is ignored. The webhook endpoint is public (no JWT required) — authentication is via the `X-Webhook-Secret` header only. Limits: 64 KB body and 10 requests a minute. The secret is stored in the database, so treat the database and its backups as confidential; click **Disable** (or `POST .../webhook/disable`) to erase it, and enable again for a new one.

**Step 3 — Verify execution**

The response returns the run ID. Poll `GET /api/v1/agents/runs/<id>` to check status, or view the run in the **Run History** tab.

---

## SSE Streaming API (Developers)

Stream agent responses token-by-token via Server-Sent Events:

```bash
curl -N "http://localhost:5000/api/v1/agents/writing-agent/stream?prompt=Hello&namespace=global" \
  -H "X-API-Key: your_api_key"
```

**Event types:**

| Event type | Payload | Description |
|-----------|---------|-------------|
| `token` | `{"type": "token", "text": "..."}` | One text chunk as it arrives |
| `done` | `{"type": "done", "run_id": "...", "tokens_in": N, "tokens_out": N}` | Stream complete; includes run ID and token counts |
| `error` | `{"type": "error", "message": "..."}` | An error occurred; run marked as failed |
| `context_degraded` | `{"type": "context_degraded"}` | Memory retrieval timed out; agent used fast fallback context — response may lack business-specific detail |

Every stream run is saved to the database automatically — the run appears in Run History with `status=done`, output, and token counts recorded.

---

## API Access (Developers)

The REST API runs at `http://localhost:5000/api/v1/`.

**Authenticate with JWT:**
```bash
# Login
curl -X POST http://localhost:5000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username":"your_user","password":"your_pass"}'

# Use token
curl http://localhost:5000/api/v1/agents \
  -H "Authorization: Bearer <access_token>"
```

**Or use an API key (scripts/automation):**
```bash
curl http://localhost:5000/api/v1/memory \
  -H "X-API-Key: your_api_key"
```

### Key Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| POST | `/auth/login` | Login, get access + refresh tokens |
| POST | `/auth/refresh` | Renew access token using refresh token |
| POST | `/auth/logout` | Revoke current session |
| GET | `/auth/me` | Current user info |
| GET | `/memory` | List memory entries |
| POST | `/memory` | Write a memory entry |
| POST | `/memory/consolidate` | Trigger memory consolidation immediately |
| GET | `/memory/hybrid-search` | Hybrid BM25+vector search with RRF reranking |
| GET | `/agents` | List all agents |
| POST | `/agents/{name}/run` | Dispatch agent run (async, returns run_id) |
| GET | `/agents/runs/{id}` | Poll run status and output |
| GET | `/agents/runs` | List all runs (filterable by namespace/status) |
| GET | `/agents/{name}/stream` | SSE streaming response (token-by-token) |
| GET | `/agents/{name}/.well-known/agent.json` | A2A Agent Card |
| GET | `/agents/{name}/conversations` | List your own saved conversations with this agent (`?namespace=`) |
| GET | `/agents/{name}/conversations/turns` | Turns of your latest conversation (used to restore history on page refresh) |
| DELETE | `/agents/{name}/conversations` | Delete your saved conversations with this agent in one namespace (`?namespace=`); audited |
| GET | `/approvals` | Actions waiting for a person's approval (admin/operator; `?status=`) |
| GET | `/approvals/{id}` | One request with the exact input that would run (admin/operator) |
| POST | `/approvals/{id}/approve` | Run it once; body `{"input_hash": "<the hash you reviewed>"}` (admin/operator) |
| POST | `/approvals/{id}/deny` | Refuse it (admin/operator) |
| POST | `/agents/{name}/runs/{id}/cancel` | Cancel a pending/running run |
| GET | `/outputs` | List outputs |
| DELETE | `/outputs/bulk` | Bulk delete outputs |
| GET | `/tickets` | List tickets |
| POST | `/tickets` | Create a ticket |
| GET | `/tickets/{id}` | Get ticket detail |
| PUT | `/tickets/{id}` | Update ticket (status, assignee, resolution) |
| DELETE | `/tickets/{id}` | Delete a ticket |
| DELETE | `/tickets/bulk` | Bulk delete tickets |
| GET | `/tickets/stats` | Ticket counts by status and priority |
| GET | `/workflows` | List workflows |
| POST | `/workflows/{name}/run` | Trigger workflow manually |
| POST | `/workflows/{name}/trigger` | Webhook trigger (public, X-Webhook-Secret auth) |
| POST | `/workflows/{name}/webhook/enable` | Enable webhook + generate secret |
| POST | `/workflows/{name}/webhook/disable` | Disable webhook and erase the secret |
| GET | `/system/status` | System health detail (auth required) |
| GET | `/health` | Public health check (no auth) |

---

## Starting the System

```powershell
.\scripts\start.ps1
```

This kills any existing processes on :5000 and :8501, starts the Flask API via waitress, verifies `/health`, then starts the Streamlit dashboard.

**Start MCP server (optional):**
```powershell
.\scripts\start_mcp.ps1
```

**First-time setup:**
```powershell
pip install -r requirements.txt
python scripts/migrate.py
python scripts/seed_agents.py
python scripts/seed_workflows.py
python scripts/seed_namespaces.py
python scripts/create_admin.py --username admin --password '<choose a strong password>'
.\scripts\start.ps1
```

---

## Cloud Sync (Supabase)

Outputs and memory can be synced to Supabase for cloud backup and sharing.

1. Create a [Supabase](https://supabase.com) project
2. Run `sync/supabase_schema.sql` in the Supabase SQL Editor
3. Add credentials to `.env`:
   ```
   SUPABASE_URL=https://your-project.supabase.co
   SUPABASE_SERVICE_KEY=your_service_role_key
   ```
4. Restart the server — auto-sync fires every 15 minutes
5. Or trigger manually from the **Settings** tab

---

## Troubleshooting

| Problem | Solution |
|---------|---------|
| Can't reach dashboard | Run `.\scripts\start.ps1` — check both ports are alive |
| Login fails | Check username/password (login is case-insensitive); after 5 failures wait 15 min or ask admin to unlock |
| "Must change password" shown | Enter current password + new password in the prompt |
| API returns 401 | Token expired — log out and log back in |
| Output won't export | Try Markdown, plain text or JSON export (`GET /outputs/<id>/export?format=markdown\|text\|json`); there is no PDF export |
| Sync fails | Verify SUPABASE_URL and SUPABASE_SERVICE_KEY in .env; restart after changes |
| Ticket comments not loading | Click the "💬 Comments" toggle — comments load on demand |
| Eval scores not appearing | Scores are async and sampled (~50% of runs) — wait ~10s after a run completes and run a few more; check API logs for Haiku errors |
| Semantic search finds nothing | Keyword search still works. If `logs/api.log` shows `KeyError '_type'` or `ChromaDB warmup FAILED`, ask your admin to run `python scripts/reindex_vectors.py` (see README → Troubleshooting) |
| Wrong model or cost label | Your admin sets `CLAUDE_MODEL` / `CLAUDE_FAST_MODEL` in `.env`; changes apply to the next run with no restart |
| Window stuck on "Starting API" | The Python found has no FacykeOS packages. Start from the folder with its own `.venv`, or create one: `py -3.11 -m venv .venv` then `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`. `start.ps1` (17.5.0 and later) names the problem and saves details in `logs/api_start_err.log`. |
| Dashboard down after `start.ps1` | Start it directly: `.venv\Scripts\python.exe -m streamlit run dashboard\app.py --server.port 8501 --server.headless true` |
| Streaming returns error | Ensure only one Flask process is on port 5000; restart with `.\scripts\start.ps1` |
| Voice input not working | Run `pip install openai-whisper`; first use downloads ~140MB model automatically |
| MCP server not found | Run `pip install mcp uvicorn` then `.\scripts\start_mcp.ps1` |
| Runs stuck as "running" | Restart server; stuck runs from crashed sessions are auto-cleaned on next health check |
| Agents not responding | Check ANTHROPIC_API_KEY in .env; verify it is not expired or rate-limited |
| ChromaDB slow on first start | Normal — sentence-transformers model loads on first request (~30-60s cold start) |
| Settings shows "rate-limited" toast | Too many rapid page loads hit the sync status endpoint; wait a few seconds and refresh |
| Settings shows "Could not fetch sync status" | Supabase sync status fetch failed — check .env SUPABASE_URL; if not configured, that section is expected |
| Sync log Select All not working | Reload the Settings page and try again; if persists, hard-refresh the browser (Ctrl+Shift+R) |
| Chat history missing after refresh | Check that Flask API is running; history loads from DB on first render of each agent/namespace pair |
| "Context unavailable" caption on response | Memory retrieval timed out for that response; subsequent messages will have full context once ChromaDB recovers |

---

## Support

Contact your admin (Romanus Igwe) or open an issue in the project repository.

**Stack versions:** Python 3.11+ · Flask 3.1 · Streamlit 1.56 · SQLite FTS5 · ChromaDB · claude-sonnet-5-5 · claude-haiku-5-5 (eval) · rank-bm25 · plotly · waitress (WSGI)
