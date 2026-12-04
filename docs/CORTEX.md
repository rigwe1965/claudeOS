# Cortex: FacykeOS that notices things before you ask

Cortex is the first layer of a proactive FacykeOS. Today an agent waits for a question. Cortex looks around on its own, decides what
deserves attention, and tells a person in one or two sentences, with a suggested next step.

**Phase 1 only recommends. It cannot act.** It has no code path that runs an agent, calls a connector, sends mail or edits a ticket.
A test enforces this. It is **off by default**: with `CORTEX_ENABLED` unset, nothing is scheduled, nothing is written, and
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
- `POST /api/v1/cortex/run`: body `{"dry_run": true}` is the default. It shows what Cortex **would** say and writes nothing,
  even when Cortex is off. `{"dry_run": false}` needs `CORTEX_ENABLED=true`.

## Switching on safely

1. Merge and deploy. Nothing changes (flag off). Migration 030 only adds two tables.
2. Run a dry run on the real data and read what it would say: `POST /api/v1/cortex/run` with `{}`.
3. Set `CORTEX_ENABLED=true` in `.env`, restart. Watch `status` and the insights for a few days. Leave `CORTEX_LLM` off at first.
4. Turn `CORTEX_LLM=true` on once the rule-based insights are useful. Cost is at most `CORTEX_MAX_LLM_CALLS_PER_DAY` Haiku-class calls a day.
5. **Switch off:** remove `CORTEX_ENABLED` and restart. Old insights stay readable; nothing else is affected.
   To remove it completely, drop the two tables.

## What comes next (not built; each needs its own approval)

- Phase 2: a page in the dashboard, and an email or chat digest of high-severity insights.
- Phase 3: a goal and preference memory per client, so ranking learns what each person acts on and what they dismiss.
- Phase 4: Cortex may *propose* an action (draft a reply, restart a workflow). A proposal goes through the existing approval gate
  (`core/approvals.py`), so a person still approves, the exact input is hashed, and it runs once.
- Phase 5, only after months of evidence: narrowly scoped, reversible actions without approval, per client and per action type, with
  a budget, a kill switch and an audit line for each.
