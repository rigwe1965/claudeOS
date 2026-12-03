"""Workflow validator and the Workflow Builder agent: what it accepts is what the engine runs."""
import re
from pathlib import Path

import pytest
import yaml

from core.tools import system_tools as st
from workflows import validate as v

ROOT = Path(__file__).resolve().parent.parent
AGENTS = {"briefing-agent", "research-agent", "writing-agent", "comms-agent", "analysis-agent"}
AGENT = yaml.safe_load((ROOT / "agents" / "definitions" / "workflow-builder-agent.yaml").read_text(encoding="utf-8"))

GOOD = """
id: wf-t-001
name: weekly-report
display_name: "Weekly Report"
trigger_type: schedule
trigger_spec: {type: cron, day_of_week: fri, hour: 17, minute: 0, timezone: Europe/Berlin}
steps:
  - step_id: research
    agent_name: research-agent
    prompt_template: "Research {topic}"
    context: {topic: portals}
  - step_id: write
    agent_name: writing-agent
    prompt_template: "Write from {previous_output} and {output_research}"
    depends_on: [research]
"""


def _problems(text):
    return v.validate(text, AGENTS)[0]


def test_good_workflow_is_valid_and_loads_in_the_engine():
    assert _problems(GOOD) == []
    from workflows.registry import load_from_yaml  # the real loader accepts the same text
    p = ROOT / "_tmp_valid.yaml"
    try:
        p.write_text(GOOD, encoding="utf-8")
        assert load_from_yaml(p).steps[1].depends_on == ["research"]
    finally:
        p.unlink(missing_ok=True)


def test_shipped_workflows_are_all_valid():
    for f in sorted((ROOT / "workflows" / "definitions").glob("*.yaml")):
        assert v.validate(f.read_text(encoding="utf-8"))[0] == [], f.name


@pytest.mark.parametrize("edit, fragment", [
    (lambda t: t.replace("agent_name: research-agent", "agent: research-agent"), "unknown field 'agent'"),
    (lambda t: t.replace("agent_name: writing-agent", "agent_name: poet-agent"), "does not exist"),
    (lambda t: t.replace("Research {topic}", "Research {{topic}}"), "double braces"),
    (lambda t: t.replace("trigger_type: schedule", "trigger_type: event"), "no event trigger"),
    (lambda t: t.replace("hour: 17", "hour: 25"), "hour must be"),
    (lambda t: t.replace("timezone: Europe/Berlin", "timezone: Mars/Base"), "not an IANA name"),
    (lambda t: t.replace(", timezone: Europe/Berlin", ""), "give a `timezone`"),
    (lambda t: t.replace("depends_on: [research]", "depends_on: [later]"), "ABOVE this one"),
    (lambda t: t.replace("{output_research}", "{output_write}"), "does not run before"),
    (lambda t: t.replace("step_id: write", "step_id: Write-It"), "snake_case"),
    (lambda t: t.replace("Research {topic}", "Research with password: hunter22"), "secret"),
    (lambda t: t.replace("name: weekly-report", "name: Weekly Report"), "lowercase words"),
    (lambda t: t.replace("{previous_output}", "{x}").replace("research\n    prompt", "research\n    prompt"), None),
])
def test_validator_catches_what_the_engine_would_choke_on(edit, fragment):
    problems = _problems(edit(GOOD))
    if fragment is None:
        assert v.validate(edit(GOOD), AGENTS)[1]  # unknown {x} is a warning, not an error
    else:
        assert any(fragment in p for p in problems), problems


def test_first_step_cannot_use_previous_output_and_bad_yaml_is_reported():
    t = GOOD.replace("Research {topic}", "Research {previous_output}")
    assert any("first step" in p for p in _problems(t))
    assert "not valid YAML" in _problems("steps: [unclosed")[0]
    assert _problems("- a list")[0].startswith("The YAML must be a mapping")


def test_fenced_yaml_is_accepted_and_the_prompt_example_is_valid():
    assert _problems("Here:\n```yaml\n" + GOOD + "\n```\n") == []
    block = re.search(r"```yaml\n(.*?)```", AGENT["system_prompt"], re.S).group(1)
    problems, _ = v.validate(block, AGENTS | {"client-manager-agent"})
    assert problems == [], problems


def test_tool_is_wired_and_prompt_requires_it():
    assert AGENT["tools"] == ["validate_workflow"]
    assert st.call_tool("validate_workflow", {"yaml": GOOD.replace("hour: 17", "hour: 99")}).startswith("INVALID")
    flat = re.sub(r"\s+", " ", AGENT["system_prompt"])
    for needed in ("Do not show YAML that has not come back VALID", "there is no event trigger", "Never assume a country",
                   "comms-agent only drafts", "Never put keys, passwords"):
        assert needed in flat
    for bad in ("WAT", "Nigeria", "{{"):
        assert bad not in AGENT["system_prompt"].replace("{{double braces}}", "")
