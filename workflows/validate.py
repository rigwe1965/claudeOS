"""Check a workflow YAML against what the engine really accepts, before anyone installs it.

Used by the Workflow Builder agent (tool `validate_workflow`) and by tests. It reads nothing from the
live database except the list of agent names, and it never installs or runs anything.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

from workflows.schemas import WorkflowDefinition, WorkflowStep

NAME_RE = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
STEP_RE = re.compile(r"^[a-z][a-z0-9_]*$")
PLACEHOLDER_RE = re.compile(r"(?<!\{)\{([A-Za-z_][A-Za-z0-9_]*)\}(?!\})")
DOUBLE_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.]*)\s*\}\}")
SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|api[_-]?key\s*[:=]\s*\S{8,}|password\s*[:=]\s*\S{4,}|BEGIN [A-Z ]*PRIVATE KEY)", re.I)
STEP_KEYS = set(WorkflowStep.model_fields)
TOP_KEYS = set(WorkflowDefinition.model_fields)
MAX_STEPS = 10


def known_agent_names() -> set[str]:
    """Agent names in the database (when available) plus the shipped definition files."""
    names: set[str] = set()
    try:
        from agents.registry import list_agents
        names |= {a.name for a in list_agents(enabled_only=False)}
    except Exception:
        pass
    try:
        defs = Path(__file__).resolve().parent.parent / "agents" / "definitions"
        for p in defs.glob("*.yaml"):
            m = re.search(r"^name:\s*(\S+)", p.read_text(encoding="utf-8"), re.M)
            if m:
                names.add(m.group(1).strip("\"'"))
    except Exception:
        pass
    return names


def extract_yaml(text: str) -> str:
    """Take the YAML out of a ```yaml fence when the text has one."""
    m = re.search(r"```(?:yaml|yml)?\s*\n(.*?)```", text, re.S)
    return m.group(1) if m else text


def validate(text: str, agents: set[str] | None = None) -> tuple[list[str], list[str]]:
    """Return (problems, warnings). No problems means the engine can load and run it."""
    problems: list[str] = []
    warnings: list[str] = []
    if yaml is None:  # pragma: no cover
        return ["pyyaml is not installed"], []
    agents = agents if agents is not None else known_agent_names()
    try:
        data = yaml.safe_load(extract_yaml(text))
    except yaml.YAMLError as exc:
        return [f"The text is not valid YAML: {str(exc).splitlines()[0]}"], []
    if not isinstance(data, dict):
        return ["The YAML must be a mapping with name, trigger_type and steps."], []

    for key in data:
        if key not in TOP_KEYS:
            problems.append(f"Unknown top-level field '{key}'. Allowed: {', '.join(sorted(TOP_KEYS))}.")

    name = data.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        problems.append("`name` must be lowercase words joined by hyphens, e.g. weekly-client-report.")
    if not data.get("display_name"):
        problems.append("`display_name` is required (a readable title).")

    ttype = data.get("trigger_type", "manual")
    spec = data.get("trigger_spec", {})
    if ttype not in ("manual", "schedule"):
        problems.append(f"trigger_type '{ttype}' is not supported. Use manual (run by a person or a webhook) or schedule. "
                        "There is no event trigger.")
    elif ttype == "manual" and spec not in ({}, None):
        warnings.append("trigger_spec is ignored for a manual workflow; use {}.")
    elif ttype == "schedule":
        problems += _check_schedule(spec)

    steps = data.get("steps")
    if not isinstance(steps, list) or not steps:
        problems.append("`steps` must be a list with at least one step.")
        steps = []
    if len(steps) > MAX_STEPS:
        problems.append(f"{len(steps)} steps is too many (maximum {MAX_STEPS}). Split it into two workflows.")

    seen: list[str] = []
    for i, step in enumerate(steps, 1):
        where = f"Step {i}"
        if not isinstance(step, dict):
            problems.append(f"{where} must be a mapping.")
            continue
        for key in step:
            if key not in STEP_KEYS:
                hint = {"id": "step_id", "agent": "agent_name", "input": "prompt_template", "output_key": "(not used: later steps read {output_<step_id>} or {previous_output})"}.get(key)
                problems.append(f"{where}: unknown field '{key}'." + (f" Use {hint}." if hint else f" Allowed: {', '.join(sorted(STEP_KEYS))}."))
        sid = step.get("step_id")
        if not isinstance(sid, str) or not STEP_RE.match(sid):
            problems.append(f"{where}: `step_id` must be snake_case, e.g. gather_news.")
        else:
            where = f"Step '{sid}'"
            if sid in seen:
                problems.append(f"{where}: duplicate step_id.")
        agent = step.get("agent_name")
        if agent not in agents:
            problems.append(f"{where}: agent '{agent}' does not exist. Available: {', '.join(sorted(agents))}.")
        tpl = step.get("prompt_template")
        if not isinstance(tpl, str) or not tpl.strip():
            problems.append(f"{where}: `prompt_template` is required (the full instruction sent to the agent).")
            tpl = ""
        if SECRET_RE.search(tpl) or SECRET_RE.search(str(step.get("context", ""))):
            problems.append(f"{where}: looks like it contains a secret (key or password). Never put secrets in a workflow.")
        for m in DOUBLE_RE.finditer(tpl):
            problems.append(f"{where}: '{{{{{m.group(1)}}}}}' uses double braces, which the engine does not fill. Write {{{m.group(1)}}}.")
        ctx = step.get("context", {})
        if ctx is not None and not isinstance(ctx, dict):
            problems.append(f"{where}: `context` must be a mapping of default values.")
            ctx = {}
        allowed = {"date", "namespace", "previous_output"} | {f"output_{s}" for s in seen} | set((ctx or {}).keys())
        for ph in sorted(set(PLACEHOLDER_RE.findall(tpl))):
            if ph.startswith("output_") and ph[7:] not in seen:
                problems.append(f"{where}: {{{ph}}} refers to a step that does not run before this one.")
            elif ph not in allowed:
                warnings.append(f"{where}: {{{ph}}} has no default in `context`; it stays empty unless the person supplies it when running.")
        if "previous_output" in tpl and not seen:
            problems.append(f"{where}: {{previous_output}} is used in the first step, which has no earlier step.")
        deps = step.get("depends_on", [])
        if not isinstance(deps, list):
            problems.append(f"{where}: `depends_on` must be a list of step ids.")
            deps = []
        for dep in deps:
            if dep not in seen:
                problems.append(f"{where}: depends_on '{dep}' must be a step listed ABOVE this one (steps run in order).")
        if step.get("on_failure", "stop") not in ("stop", "continue"):
            problems.append(f"{where}: on_failure must be stop or continue.")
        t = step.get("timeout_seconds", 300)
        if not isinstance(t, int) or not 10 <= t <= 3600:
            problems.append(f"{where}: timeout_seconds must be a whole number from 10 to 3600.")
        if isinstance(sid, str):
            seen.append(sid)

    if not problems:
        try:
            WorkflowDefinition(**{**data, "id": data.get("id") or "check", "steps": [WorkflowStep(**s) for s in steps]})
        except Exception as exc:  # the engine's own model has the last word
            problems.append(f"The engine cannot load this: {str(exc).splitlines()[0]}")
    return problems, warnings


def _check_schedule(spec: Any) -> list[str]:
    if not isinstance(spec, dict):
        return ["For a schedule, trigger_spec must be a mapping, e.g. {type: cron, day_of_week: mon-fri, hour: 7, minute: 0, timezone: Europe/Berlin}."]
    out: list[str] = []
    kind = spec.get("type")
    if kind == "cron":
        for key in spec:
            if key not in ("type", "day_of_week", "hour", "minute", "timezone"):
                out.append(f"trigger_spec: unknown field '{key}' for cron. Allowed: day_of_week, hour, minute, timezone (no cron strings).")
        if not isinstance(spec.get("hour", 0), int) or not 0 <= spec.get("hour", 0) <= 23:
            out.append("trigger_spec: hour must be a whole number 0 to 23.")
        if not isinstance(spec.get("minute", 0), int) or not 0 <= spec.get("minute", 0) <= 59:
            out.append("trigger_spec: minute must be a whole number 0 to 59.")
        tz = spec.get("timezone")
        if tz:
            try:
                from zoneinfo import ZoneInfo
                ZoneInfo(str(tz))
            except Exception:
                out.append(f"trigger_spec: timezone '{tz}' is not an IANA name (e.g. Europe/Berlin, Asia/Tokyo).")
        else:
            out.append("trigger_spec: give a `timezone` (IANA name) so the time means what the person expects.")
        if not out:
            try:
                from apscheduler.triggers.cron import CronTrigger
                CronTrigger(day_of_week=spec.get("day_of_week", "*"), hour=spec.get("hour", 0), minute=spec.get("minute", 0),
                            timezone=str(tz))
            except Exception as exc:
                out.append(f"trigger_spec: the scheduler rejects this: {exc}")
    elif kind == "interval":
        total = sum(int(spec.get(k, 0) or 0) for k in ("hours", "minutes", "seconds"))
        if total <= 0:
            out.append("trigger_spec: an interval needs hours, minutes or seconds above zero.")
        elif total < 300:
            out.append("trigger_spec: intervals under 5 minutes are not allowed for agent workflows (cost and rate limits).")
    else:
        out.append("trigger_spec.type must be cron or interval.")
    return out


def report(text: str, agents: set[str] | None = None) -> str:
    """Plain-text result for the agent tool."""
    problems, warnings = validate(text, agents)
    if problems:
        lines = [f"INVALID: {len(problems)} problem(s). Fix all of them and validate again."]
        lines += [f"- {p}" for p in problems]
    else:
        lines = ["VALID: the engine can load and run this workflow."]
    if warnings:
        lines += ["Warnings:"] + [f"- {w}" for w in warnings]
    return "\n".join(lines)
