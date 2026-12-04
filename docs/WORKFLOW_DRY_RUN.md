# Workflow dry run

Before you run (or schedule) a workflow, a dry run tells you whether it would work, without running it.

**Where:** Workflows page, **Dry run (checks only, no cost)** under the Run button. API: `POST /api/v1/workflows/<name>/dry-run` with optional `{"namespace": "...", "context": {...}}` (admin, operator).

**What it checks**
- Each step's agent exists, is enabled, and its namespace lock fits the namespace the run would use.
- `depends_on` names an earlier step; step ids are unique; the workflow has steps.
- A schedule trigger is a known type with valid values.
- Every `{placeholder}` can be filled from the context, the built-ins (`date`, `namespace`, `previous_output`) or an earlier step (`{output_<step_id>}`). An unfilled one is a warning: a real run would send the literal text to the agent.
- The prompt each step would send (first 400 characters; earlier outputs shown as `<output of step>`).
- A worst-case cost: prompt size plus each agent's `max_tokens`, at that agent's model price.

**What it never does:** call a model, run an agent, create a run record or output, read memory or client data, or cost anything. A test enforces that dispatch, run and run-record creation are never reached.

Errors mean a real run would fail or never start. Warnings are worth reading but do not block.
