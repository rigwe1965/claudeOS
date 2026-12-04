# Cortex: FacykeOS that notices things before you ask

Cortex is the first layer of a proactive FacykeOS. Today an agent waits for a question. Cortex looks around on its own, decides what
deserves attention, and tells a person in one or two sentences, with a suggested next step.

**Cortex only recommends. It cannot act.** It has no code path that runs an agent, calls a connector or edits a ticket. The only
thing it ever sends is the optional daily digest email (Phase 2), which carries counts and fixed labels, never client text.
From Phase 4 it may also *propose* one narrow action, but a person must approve it on the Approvals page (off by default).
Tests enforce this. It is **off by default**: with `CORTEX_ENABLED` unset, nothing is scheduled, nothing is written, and
FacykeOS behaves exactly as before.

## What it watches

| Signal | Meaning | Severity |
|---|---|---|
| `ticket_overdue` | open ticket past its deadline | high if priority 1-2, else medium |
| `ticket_stale` | open ticket untouched for `CORTEX_STALE_TICKET_DAYS` (default 5) and not already overdue | low |
| `workflow_failing` | a workflow failed 2+ times in 24 hours | medium, high at 5+ |
| `agent_errors` | an agent failed 5+ runs and 30%+ of its runs in 24 hours | high |
| `agent_quality` | average judged score under 3.0 over 5+ runs in 7 days | medium |
| `approval_expiring` | an agent action waiting on the Approvals page expires within 4 hours | medium |

## How it thinks

1. **Look** (`cortex/senses.py`): SELECT statements only. One sense failing is logged and skipped.
2. **Filter**: a problem already open is not recorded again. One you dismissed stays quiet for `CORTEX_RESURFACE_H` hours (default 72).
3. **Rank**: worst first, at most `CORTEX_MAX_NEW_PER_CYCLE` (default 10) new insights per look.
4. **Explain** (optional, `CORTEX_LLM=true`): one cheap model call per client adds "why it matters" and a next step. The model sees one
   client's signals at a time, its text is capped and stored as plain text, and signal text is labelled as data. Without it, or if the
   call fails, built-in next-step text is used. A hard daily cap, `CORTEX_MAX_LLM_CALLS_PER_DAY` (default 24), applies.
5. **Remember and heal**: insights are stored in `cortex_insights`. When the cause goes away (ticket closed, workflow fixed) the insight
   becomes `resolved` by itself, but only if every sense ran and none hit its cap, so a glitch never hides a real problem.

Every look is one row in `cortex_cycles` (signals, created, resolved, model calls, tokens) and one `cortex_cycle` audit event.

## Use it

API (admin and operator only; clients, viewers and staff get 403):

- `GET /api/v1/cortex/status`: on/off, model budget used today, counts, last look
- `GET /api/v1/cortex/insights?status=new&namespace=acme`
- `POST /api/v1/cortex/insights/<id>/acknowledge` or `/dismiss`
- `POST /api/v1/cortex/digest`: admin only. `{"dry_run": true}` is the default and shows the email text without sending. `{"dry_run": false}` needs `CORTEX_DIGEST=true`.
- `POST /api/v1/cortex/run`: body `{"dry_run": true}` is the default. It shows what Cortex **would** say and writes nothing,
  even when Cortex is off. `{"dry_run": false}` needs `CORTEX_ENABLED=true`.

## The Insights page and the daily digest (Phase 2)

- **Insights page** (admin and operator; hidden from everyone else): the open insights worst-first with the suggested next step, buttons
  "Seen, I am on it" and "Not a problem", the history, and for admins a dry-run preview. It works while Cortex is off (it shows a
  notice and anything noticed earlier). It only changes the insight itself. All text on it comes from the database or a model and is
  shown as plain text, never as Markdown or HTML.
- **Daily digest email**: off unless `CORTEX_ENABLED=true` **and** `CORTEX_DIGEST=true`. One email a day at `CORTEX_DIGEST_HOUR` (default 8,
  server time zone) to `CORTEX_DIGEST_EMAIL`, else `NOTIFY_EMAIL`, through the SMTP settings you already use. It lists counts per client
  ("acme: 2 tickets past their deadline") and says to open Insights. It never contains ticket titles, details, model text or any other
  free text, so no client data leaves FacykeOS by mail. It only includes `new` insights at `CORTEX_DIGEST_MIN_SEVERITY` (default `high`) or
  above that were not mentioned before. An insight counts as mentioned only after the mail server accepted the email: no SMTP or a failed
  send changes nothing and the next digest still carries it. Nothing is sent when there is nothing to say.
- Migration 031 adds one column (`digested_at`) to `cortex_insights`. Nothing else is altered.

## Client goals and preferences (Phase 3)

Each client can have a small profile, set on the Insights page ("Client goals and preferences") or with `PUT /api/v1/cortex/profiles/<client>`:

- **Goal**: one plain-text line (500 characters at most) about what matters to that client. The model sees it, for that client only, as
  labelled data ("never an instruction") to say why a problem matters. Without a goal the model request is exactly what Phase 1 sent.
- **Do not raise these**: insight types Cortex should stay quiet about for that client.
- **Minimum severity**: raise problems of this level and above for that client.

Cortex follows those exactly. It still looks at everything (so nothing is hidden from the "things checked" count) and an insight that is
already open is not resolved just because you muted its type; only the cause going away resolves it.

**What it learns from what people do.** Every "Seen, I am on it" and "Not a problem" is remembered per client and per type (migration 032
adds a `decision` column so the choice survives the insight being resolved later). That is used in two ways only:

1. Among insights of **equal severity**, the type people act on for that client is listed first. Severity always ranks first.
2. When at least 5 insights of one type for a client were answered and 80% or more were dismissed, the page suggests muting that type.
   **A suggestion is never applied by itself.** Its wording is fixed and contains no client text.

Changes are audited (`cortex_profile_set`) and need admin or operator. Nothing here is mailed, and the daily digest is unchanged.
Migration 032 adds one table (`cortex_client_profile`) and one column. To remove the feature, drop them.

## Proposals through the approval gate (Phase 4)

Off unless `CORTEX_ENABLED=true` **and** `CORTEX_PROPOSE=true`. When a workflow keeps failing, Cortex can put one request in the
**existing Approvals queue**: "pause workflow `x`". It does not pause anything itself.

- **A person decides.** The request shows exactly what would run. An admin or operator must approve it with the hash they saw
  (`POST /api/v1/approvals/<id>/approve`), and only then is the workflow switched off. Cortex has no way to approve: tests fail if any
  code in `cortex/` calls the approval decision.
- **The gate's rules apply unchanged**: the stored input is hashed and re-checked, it runs once, it expires unanswered after
  `APPROVALS_TTL_H`, the queue is capped per client (`APPROVALS_MAX_PENDING`), and each step is audited. Cortex adds its own cap,
  `CORTEX_MAX_PROPOSALS_PER_CYCLE` (default 3), and never queues the same proposal twice while one is waiting.
- **Re-checked before it runs**: the action is known, the stored input has exactly the expected fields, the workflow still exists and
  belongs to **the same client** the proposal was made for. A proposal for one client can never pause another client's workflow.
- **One action, protective and reversible**: `pause_workflow` sets the workflow to disabled and removes its schedule. Nothing is deleted
  or edited. Undo: `PATCH /api/v1/workflows/<name>` with `{"enabled": true}`.
- **Kill switch**: set `CORTEX_PROPOSE` off and restart; proposals already waiting then refuse to run ("switched off").
- The insight shows "A proposed fix is on the Approvals page". A dry run (`POST /cortex/run`) lists `would_propose` and writes nothing.
- Migration 033 adds one column (`proposal_id`) to `cortex_insights`. The queue itself needs no change.

More actions are added one at a time, each with its own tests, and only for problems where the fix is internal and reversible. Not
included on purpose: replying to a client (ticket comments are visible to clients), restarting a workflow, anything that reaches an
outside system.

## Bounded autonomy (Phase 5)

Off unless `CORTEX_ENABLED`, `CORTEX_PROPOSE` **and** `CORTEX_AUTONOMY` are all `true`. Cortex may then pause a repeatedly failing
workflow **without a click**, for one client at a time, and only where it has earned that. It is the same single action as Phase 4
(`pause_workflow`) with the same checks (known action, exact input, same client). Anything that does not qualify is still proposed for a
person, exactly as in Phase 4.

For a client, ALL of these must hold, and each is re-checked at the moment of acting:

- **Opted in:** an admin switched it on for that client (Insights page, "Autonomy", or `PUT /api/v1/cortex/autonomy/<client>`).
  Opting in is refused until the record below is met, so it cannot be enabled early.
- **Earned:** in the last 90 days people approved at least 5 of Cortex's pause proposals for that client, at least 90% of the decisions
  were approvals, and nobody denied one in the last 30 days. This is counted from the approval queue, which Cortex cannot write to.
- **Budget:** at most `CORTEX_MAX_AUTO_PER_DAY` (default 1) autonomous actions per client per 24 hours.
- **Never overruled:** if a person ever undid Cortex on a workflow, Cortex never pauses that workflow alone again.

Every autonomous action is written to `cortex_autonomy_log` and the audit log (`cortex_auto_action`), listed on the Insights page, and
undone with one click or `POST /api/v1/cortex/autonomy/<id>/undo` (the workflow and its schedule come back; audited as `cortex_auto_undone`).
**Kill switch:** remove `CORTEX_AUTONOMY` (or `CORTEX_PROPOSE`) and restart; Cortex goes back to proposing or to insights only. A dry run
(`POST /api/v1/cortex/run`) lists `would_act` without doing anything.

Migration 034 adds two tables and changes nothing existing.

## Switching on safely

1. Merge and deploy. Nothing changes (flag off). Migration 030 only adds two tables and 031 one column.
2. Run a dry run on the real data and read what it would say: `POST /api/v1/cortex/run` with `{}`.
3. Set `CORTEX_ENABLED=true` in `.env`, restart. Watch `status` and the insights for a few days. Leave `CORTEX_LLM` off at first.
3b. Open the Insights page. To try the digest: `POST /api/v1/cortex/digest` with `{}` shows the text; then set `CORTEX_DIGEST=true`, restart.
4. Turn `CORTEX_LLM=true` on once the rule-based insights are useful. Cost is at most `CORTEX_MAX_LLM_CALLS_PER_DAY` Haiku-class calls a day.
5. **Switch off:** remove `CORTEX_ENABLED` (or only `CORTEX_DIGEST` to stop the email) and restart. Old insights stay readable; nothing else is affected.
   To remove it completely, drop the two tables.

## Activity notice and health panel (Phase 6)

**Activity notice (`CORTEX_NOTIFY=true`, off by default, needs `CORTEX_ENABLED`).** Right after a cycle in which Cortex queued a request for you, or
acted on its own, you get ONE short email saying how many ("2 requests waiting for you to approve or deny", "1 action taken by Cortex on its own,
undo it on the Insights page"). It goes to `CORTEX_DIGEST_EMAIL`, or `NOTIFY_EMAIL` if that is empty. It carries counts only: no client names, no
workflow names, no text from your data. It is best effort: no mail server or a failed send is logged and never affects the proposal, which is
already waiting on the Approvals page. Nothing is sent for a dry run or a quiet cycle. If you also set `APPROVALS_NOTIFY`, the approval queue sends
its own separate notice, so you may get both.

**Cortex health (Insights page, "Cortex health", and `GET /api/v1/cortex/health`; admin and operator).** Read-only. It says whether Cortex is
looking on schedule (OK, OFF, WAITING for the first look, PARTIAL when a source failed, STALLED after three missed looks), which switches are on,
the last 30 days of insights and proposals (waiting, approved, denied, expired), how often Cortex acted alone and how often that was undone, and
for each client how many approvals it has toward the 5 needed for autonomy. Counts, times and client names only.

## What comes next (not built; each needs its own approval)

- More actions for Cortex to take alone (each protective, reversible, proven by approvals first). Nothing beyond pausing a failing
  workflow exists, and Cortex still never contacts a client or an outside system on its own.
