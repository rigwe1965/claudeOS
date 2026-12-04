# Usage ledger and spend limits

What the model calls cost, per client, per model, per day, and an optional monthly ceiling. Nothing here changes what an agent does until you switch enforcement on.

## What is recorded
Every call to the model writes one row to `llm_usage`: when, which client, what kind of call (`agent`, `stream`, `tool`, `eval`, `consolidation`, `cortex`), which agent, the model that answered, input / output / cached tokens, and an **estimated** cost. Costs come from the list prices in `core/models.py` (cached input is priced at 10% of the input price, a cache write at 125%). Only numbers and names are stored, never prompts or answers.

The older per-client view on the Client Usage page prices every token at the default model's rate and only sees agent runs. The ledger is the exact one: a Haiku eval call is priced as Haiku, and tool-loop steps, evals, consolidation and Cortex calls are included. History starts when this feature is deployed (the ledger is not back-filled).

## Where to look
**Observability > Spend and Limits** (admin and operator): month-to-date against each limit, the last 30 days by day, model, source, client and agent. API: `GET /api/v1/usage/summary` (a client or viewer only ever sees their own client), `GET /api/v1/usage/budgets`.

## Limits
An admin sets a monthly USD limit per client, or for the whole system (`*`), on that tab or with `PUT /api/v1/usage/budgets/<client>` and `{"monthly_usd": 50}` (`null` removes it). Months are UTC calendar months. Changes are audited.

A limit does nothing but show a bar until **`USAGE_BUDGET_ENFORCE=true`**. Then, for a client at its limit (or when the whole system is at its limit):
- a new agent run, workflow step or chat message fails at once with a plain message (no amounts), before anything is spent;
- eval, memory consolidation and Cortex explanations are skipped quietly (a run is never affected by those);
- a run already in progress finishes.
An admin raises the limit and the next call goes through. If the meter itself fails, calls are allowed: a broken meter must not stop the business.

## Alerts
**`USAGE_ALERTS=true`** (off by default) sends, to `USAGE_ALERT_EMAIL` or `NOTIFY_EMAIL`: one mail at `USAGE_WARN_PCT` (default 80) of a limit, one when it is reached, and one when a day's spend is at least 3x the recent daily average and at least $1 (a client needs 3 days of history first). Each goes out once per month (spike: once per day). They carry the client name and amounts only, and are sent on a background thread so a slow mail server never slows a run.

## Rollout, and switching off
1. Deploy. The ledger records on its own; nothing else changes. Watch the tab for a few days.
2. Set limits that are well above normal spend, with `USAGE_BUDGET_ENFORCE` still off, and turn on `USAGE_ALERTS`.
3. Turn `USAGE_BUDGET_ENFORCE=true` last.
**Off:** remove `USAGE_BUDGET_ENFORCE` / `USAGE_ALERTS` and restart. `USAGE_LEDGER=false` stops recording. The tables can stay.
