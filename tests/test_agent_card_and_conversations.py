"""A2A agent cards (Phase 12.3) and stored multi-turn conversations (Phase 13.4): the read side.

Nothing in the code writes conversations yet (save_conversation_turn / get_or_create_conversation have no caller), so these tests
store turns directly and check what the API returns and who may see it.
"""
from __future__ import annotations

import pytest

AGENT = "research-agent"


@pytest.fixture(autouse=True)
def _agents(fresh_db):
    from agents.registry import seed_from_directory
    seed_from_directory()


def _login(client, username, role, namespace=None):
    from core.auth import create_user
    from core.database import get_db
    if namespace:
        with get_db() as conn:
            conn.execute("INSERT OR IGNORE INTO namespaces (id, slug, display_name) VALUES (?, ?, ?)", (namespace, namespace, namespace))
    create_user(username, "Passw0rd-Test1!", role=role, namespace=namespace)
    resp = client.post("/api/v1/auth/login", json={"username": username, "password": "Passw0rd-Test1!"})
    assert resp.status_code == 200, resp.json
    return {"Authorization": f"Bearer {resp.json['access_token']}"}


def _store(namespace, session, turns):
    from agents.executor import get_or_create_conversation, save_conversation_turn
    cid = get_or_create_conversation(session, AGENT, namespace, "someone")
    for i, (role, text) in enumerate(turns):
        save_conversation_turn(cid, i, role, text)
    return cid


# ── Agent card ────────────────────────────────────────────────────────────────

def test_agent_card_requires_login(client):
    assert client.get(f"/api/v1/agents/{AGENT}/.well-known/agent.json").status_code == 401


def test_agent_card_unknown_agent(client, auth_headers):
    assert client.get("/api/v1/agents/no-such-agent/.well-known/agent.json", headers=auth_headers).status_code == 404


def test_agent_card_describes_the_agent_and_its_endpoints(client, auth_headers):
    resp = client.get(f"/api/v1/agents/{AGENT}/.well-known/agent.json", headers=auth_headers)
    assert resp.status_code == 200
    card = resp.json
    assert card["name"] == AGENT
    assert card["capabilities"] == {"streaming": True, "multiTurn": True, "multiModal": True}
    assert card["input"]["required"] == ["prompt"]
    assert card["endpoints"]["run"].endswith(f"/agents/{AGENT}/run")
    assert card["endpoints"]["stream"].endswith(f"/agents/{AGENT}/stream")
    assert card["endpoints"]["agentCard"].endswith(f"/agents/{AGENT}/.well-known/agent.json")
    assert card["auth"]["type"] == "bearer"


def test_agent_card_leaks_no_secrets(client, auth_headers):
    text = client.get(f"/api/v1/agents/{AGENT}/.well-known/agent.json", headers=auth_headers).get_data(as_text=True).lower()
    for word in ("api_key", "secret", "password", "sk-"):
        assert word not in text.replace("x-api-key", "")


# ── Conversations ─────────────────────────────────────────────────────────────

def test_conversations_require_login(client):
    assert client.get(f"/api/v1/agents/{AGENT}/conversations").status_code == 401
    assert client.get(f"/api/v1/agents/{AGENT}/conversations/turns").status_code == 401


def test_no_conversation_gives_an_empty_answer(client, auth_headers):
    resp = client.get(f"/api/v1/agents/{AGENT}/conversations/turns?namespace=global", headers=auth_headers)
    assert resp.status_code == 200
    assert resp.json == {"turns": [], "conversation_id": None, "count": 0}


def test_latest_turns_come_back_in_order_and_respect_the_limit(client, auth_headers):
    cid = _store("global", "s1", [("user", "one"), ("assistant", "two"), ("user", "three")])
    resp = client.get(f"/api/v1/agents/{AGENT}/conversations/turns?namespace=global", headers=auth_headers)
    assert resp.json["conversation_id"] == cid
    assert [t["content"] for t in resp.json["turns"]] == ["one", "two", "three"]
    limited = client.get(f"/api/v1/agents/{AGENT}/conversations/turns?namespace=global&limit=2", headers=auth_headers)
    assert [t["content"] for t in limited.json["turns"]] == ["two", "three"]


def test_a_conversation_is_listed_for_its_own_namespace_only(client, auth_headers):
    _store("acme", "s-acme", [("user", "hello acme")])
    _store("other", "s-other", [("user", "hello other")])
    resp = client.get(f"/api/v1/agents/{AGENT}/conversations?namespace=acme", headers=auth_headers)
    assert [c["namespace"] for c in resp.json["conversations"]] == ["acme"]


def test_a_client_only_ever_sees_its_own_namespace(client):
    _store("acme", "s-acme", [("user", "acme secret plan")])
    _store("other", "s-other", [("user", "other client private note")])
    headers = _login(client, "acme-client", "client", "acme")

    listed = client.get(f"/api/v1/agents/{AGENT}/conversations?namespace=other", headers=headers)
    assert [c["namespace"] for c in listed.json["conversations"]] == ["acme"]

    turns = client.get(f"/api/v1/agents/{AGENT}/conversations/turns?namespace=other", headers=headers)
    texts = [t["content"] for t in turns.json["turns"]]
    assert texts == ["acme secret plan"]
    assert "other client private note" not in turns.get_data(as_text=True)


def test_a_client_without_a_namespace_is_refused(client):
    headers = _login(client, "no-ns-client", "client", None)
    assert client.get(f"/api/v1/agents/{AGENT}/conversations/turns", headers=headers).status_code == 403
