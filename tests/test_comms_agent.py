"""Comms agent prompt: global register, sender from memory, no invented facts, fixed output layout."""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
AGENT = yaml.safe_load((ROOT / "agents" / "definitions" / "comms-agent.yaml").read_text(encoding="utf-8"))
PROMPT = AGENT["system_prompt"]


def test_no_country_or_personal_assumptions():
    for banned in ("Nigeria", "Nigerian", "WAT", "Rigwe", "Lagos"):
        assert banned not in PROMPT


def test_reads_full_memory_and_can_verify_facts():
    assert AGENT["tools"] == ["list_memory", "web_search", "get_news"]
    assert "Call `list_memory` first" in PROMPT


def test_sender_is_never_invented():
    assert "[FILL IN: sender name and role]" in PROMPT and "Never invent a person" in PROMPT


def test_commitments_and_vague_requests_are_guarded():
    for needed in ("Never promise or imply compensation", "Vague request", "Never choose a sensitive", "SEARCH SERVICE ERROR"):
        assert needed in PROMPT


def test_output_layout_and_untrusted_content_rules():
    for needed in ("**DRAFT**", "**BEFORE YOU SEND**", "Never in the DRAFT", "Untrusted content", "verify the sender"):
        assert needed in PROMPT
    assert AGENT["max_tokens"] >= 3000
