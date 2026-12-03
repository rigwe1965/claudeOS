"""Workflow engine: step default values fill the prompt, and a step whose dependency failed is skipped."""
from unittest.mock import patch

import pytest

from workflows import pipeline
from workflows.schemas import WorkflowDefinition, WorkflowStep


def _wf(steps):
    return WorkflowDefinition(id="w1", name="t", display_name="T", steps=steps)


@pytest.fixture
def engine(monkeypatch):
    """Run a workflow with a fake dispatcher; returns (prompts sent, step statuses)."""
    sent, results = [], {}

    def fake_dispatch(agent_name, req, block=True):
        sent.append((agent_name, req.prompt))
        return f"run-{len(sent)}"

    def fake_fetch(run_id):
        idx = int(run_id.split("-")[1]) - 1
        agent = sent[idx][0]
        if agent == "failing-agent":
            return {"status": "failed", "error": "boom"}
        return {"status": "done", "output": {"text": f"out-{idx}"}, "tokens_in": 1, "tokens_out": 1}

    monkeypatch.setattr("agents.dispatcher.dispatch", fake_dispatch)
    monkeypatch.setattr(pipeline, "_fetch_run_record", fake_fetch)
    monkeypatch.setattr(pipeline, "_update_run", lambda *a, **k: results.update({"final": (a[1], k)}))
    monkeypatch.setattr(pipeline, "_increment_run_count", lambda n: None)

    def run(steps, context=None):
        out = pipeline.run(_wf(steps), "rid", context or {}, "test")
        return sent, out

    return run


def test_step_default_values_fill_the_prompt(engine):
    step = WorkflowStep(step_id="a", agent_name="research-agent", prompt_template="Research {topic} for {client}",
                        context={"topic": "portals", "client": "Northwind"})
    sent, _ = engine([step])
    assert sent[0][1] == "Research portals for Northwind"


def test_caller_context_beats_step_default(engine):
    step = WorkflowStep(step_id="a", agent_name="research-agent", prompt_template="Research {topic}", context={"topic": "default"})
    sent, _ = engine([step], {"topic": "chosen"})
    assert sent[0][1] == "Research chosen"


def test_step_after_a_failed_dependency_is_skipped(engine):
    steps = [WorkflowStep(step_id="a", agent_name="failing-agent", prompt_template="x", on_failure="continue"),
             WorkflowStep(step_id="b", agent_name="writing-agent", prompt_template="y", depends_on=["a"])]
    sent, out = engine(steps)
    assert [a for a, _ in sent] == ["failing-agent"]          # b never ran
    assert [s["status"] for s in out["steps"]] == ["failed", "skipped"]
