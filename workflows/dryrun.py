"""Workflow dry run: check what a run WOULD do, without doing it.

No model call, no agent run, no run record, no output, no memory read, no cost.
It only reads the workflow and agent definitions, so it is safe at any time.

Checks, per step: the agent exists and is enabled, the agent's namespace lock
fits, depends_on points at an earlier step, every {placeholder} in the prompt
can be filled (context, built-ins, or an earlier step's output), and the
worst-case token cost. For the workflow: the trigger is valid and the
namespace is allowed.
"""
from __future__ import annotations

import string
from typing import Optional

from workflows.schemas import WorkflowDefinition

_BUILTIN = {"date", "previous_output", "namespace"}
_PREVIEW = 400


def _placeholders(template: str) -> list[str]:
    names: list[str] = []
    try:
        for _, field, _, _ in string.Formatter().parse(template):
            if field:
                # {a.b} and {a[0]} are looked up by the first part only
                names.append(field.replace("[", ".").split(".")[0])
    except ValueError:
        return ["<malformed braces>"]
    return names


def _check_trigger(wf: WorkflowDefinition) -> list[dict]:
    if wf.trigger_type != "schedule":
        return []
    from workflows.scheduler import _build_trigger
    try:
        trig = _build_trigger(wf.trigger_spec or {})
    except Exception as e:
        return [{"level": "error", "message": f"Schedule is invalid: {e}"}]
    if trig is None:
        kind = (wf.trigger_spec or {}).get("type", "")
        return [{"level": "error", "message": f"Unknown schedule type {kind!r}: it would never run."}]
    return []


def dry_run(wf: WorkflowDefinition, context: Optional[dict] = None, namespace: Optional[str] = None) -> dict:
    """Return {ok, problems, steps, estimate}. Never raises for a bad workflow."""
    from agents.registry import get_by_name
    from core.models import estimate_cost

    context = dict(context or {})
    ns = namespace or context.get("namespace") or wf.namespace
    context["namespace"] = ns
    problems: list[dict] = _check_trigger(wf)

    if not wf.enabled:
        problems.append({"level": "warning", "message": "Workflow is disabled: a real run is refused."})
    if not wf.steps:
        problems.append({"level": "error", "message": "Workflow has no steps."})

    seen: list[str] = []
    steps_out: list[dict] = []
    total_cost = 0.0
    total_out = 0

    for step in wf.steps:
        issues: list[dict] = []
        if step.step_id in seen:
            issues.append({"level": "error", "message": f"Step id {step.step_id!r} is used twice."})

        for dep in step.depends_on:
            if dep not in seen:
                issues.append({"level": "error", "message": f"Depends on {dep!r}, which is not an earlier step."})

        agent = get_by_name(step.agent_name)
        model = None
        max_tokens = 0
        if agent is None:
            issues.append({"level": "error", "message": f"Agent {step.agent_name!r} does not exist."})
        else:
            model, max_tokens = agent.model, agent.max_tokens
            if not agent.enabled:
                issues.append({"level": "error", "message": f"Agent {step.agent_name!r} is disabled."})
            if agent.namespace_lock and agent.namespace_lock != ns:
                issues.append({"level": "error", "message": (
                    f"Agent is locked to namespace {agent.namespace_lock!r}, run would use {ns!r}.")})

        available = set(_BUILTIN) | set(context) | set(step.context or {})
        available |= {f"output_{s}" for s in seen}
        missing = sorted({p for p in _placeholders(step.prompt_template) if p not in available})
        for p in missing:
            later = p.startswith("output_") and p[len("output_"):] in {s.step_id for s in wf.steps}
            hint = "that step runs later" if later else "it would be sent to the agent as the literal text"
            issues.append({"level": "warning", "message": f"Placeholder {{{p}}} has no value ({hint})."})

        if seen == [] and "previous_output" in _placeholders(step.prompt_template):
            issues.append({"level": "warning", "message": "{previous_output} is used in the first step: it is always empty."})

        from workflows.pipeline import _resolve_template
        preview_outputs = {s: f"<output of {s}>" for s in seen}
        resolved = _resolve_template(step.prompt_template, context, preview_outputs)

        # Worst case: prompt ~4 chars/token, the agent answers up to max_tokens.
        tin = max(1, len(resolved) // 4)
        cost = estimate_cost(tin, max_tokens, model) if model else 0.0
        total_cost += cost
        total_out += max_tokens

        steps_out.append({
            "step_id": step.step_id,
            "agent": step.agent_name,
            "model": model,
            "on_failure": step.on_failure,
            "prompt_preview": resolved[:_PREVIEW],
            "max_cost_usd": round(cost, 4),
            "issues": issues,
        })
        seen.append(step.step_id)

    all_levels = [p["level"] for p in problems] + [i["level"] for s in steps_out for i in s["issues"]]
    return {
        "workflow": wf.name,
        "namespace": ns,
        "ok": "error" not in all_levels,
        "problems": problems,
        "steps": steps_out,
        "estimate": {"max_output_tokens": total_out, "max_cost_usd": round(total_cost, 4),
                     "note": "Worst case: every step answers up to its token limit. Nothing was run."},
    }
