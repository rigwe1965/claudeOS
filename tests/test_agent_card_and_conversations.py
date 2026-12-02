"""A2A agent cards (Phase 12.3) and stored multi-turn conversations (Phase 13.4): the read side.

Conversations are written when a streamed chat finishes (agents.executor.record_exchange). A person only ever sees their own.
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


def _store(namespace, session, turns, username="admin"):
    from agents.executor import get_or_create_conversation, save_conversation_turn
    cid = get_or_create_conversation(session, AGENT, namespace, username)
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
    _store("acme", "s-acme", [("user", "acme secret plan")], "acme-client")
    _store("other", "s-other", [("user", "other client private note")], "other-client")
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


# ── Writing the history (the streamed chat) ──────────────────────────────────

def _fake_stream(*pieces, fail=False):
    def _gen(**_kwargs):
        for piece in pieces:
            yield piece
        if fail:
            raise RuntimeError("model down")
        yield {"_done": True, "tokens_in": 3, "tokens_out": 4}
    return _gen


def _chat(client, headers, prompt, namespace="global", stream=None):
    from unittest.mock import patch
    with patch("agents.executor.execute_stream", stream or _fake_stream("Hello ", "world")),          patch("agents.executor._trigger_eval"):
        resp = client.post(f"/api/v1/agents/{AGENT}/stream", json={"prompt": prompt, "namespace": namespace}, headers=headers)
        resp.get_data()          # drain the event stream so the generator runs to the end
    assert resp.status_code == 200
    return resp


def _turns(client, headers, namespace="global"):
    return client.get(f"/api/v1/agents/{AGENT}/conversations/turns?namespace={namespace}", headers=headers).json


def test_a_finished_chat_is_stored_and_comes_back_after_a_refresh(client, auth_headers):
    _chat(client, auth_headers, "What is new?")
    got = _turns(client, auth_headers)
    assert [(t["role"], t["content"]) for t in got["turns"]] == [("user", "What is new?"), ("assistant", "Hello world")]
    assert got["turns"][1]["tokens_in"] == 3 and got["turns"][1]["tokens_out"] == 4


def test_the_next_question_continues_the_same_conversation(client, auth_headers):
    _chat(client, auth_headers, "first")
    _chat(client, auth_headers, "second")
    got = _turns(client, auth_headers)
    assert [t["content"] for t in got["turns"]] == ["first", "Hello world", "second", "Hello world"]
    assert len(client.get(f"/api/v1/agents/{AGENT}/conversations?namespace=global", headers=auth_headers).json["conversations"]) == 1


def test_two_people_in_one_namespace_never_see_each_others_chat(client, auth_headers):
    other = _login(client, "second-admin", "operator")
    _chat(client, auth_headers, "my private question")
    assert _turns(client, other)["turns"] == []
    assert client.get(f"/api/v1/agents/{AGENT}/conversations?namespace=global", headers=other).json["conversations"] == []
    _chat(client, other, "their question")
    assert [t["content"] for t in _turns(client, auth_headers)["turns"]] == ["my private question", "Hello world"]


def test_a_client_chat_is_stored_in_the_clients_own_namespace(client):
    headers = _login(client, "acme-client", "client", "acme")
    _chat(client, headers, "ask from acme", namespace="someone-elses")      # a client cannot choose the namespace
    assert [t["content"] for t in _turns(client, headers)["turns"]] == ["ask from acme", "Hello world"]
    from core.database import get_db
    with get_db() as conn:
        assert [r["namespace"] for r in conn.execute("SELECT namespace FROM agent_conversations").fetchall()] == ["acme"]


def test_a_failed_chat_stores_nothing(client, auth_headers):
    _chat(client, auth_headers, "will fail", stream=_fake_stream("partial", fail=True))
    assert _turns(client, auth_headers)["turns"] == []


def test_stored_text_is_capped_and_a_storage_failure_never_breaks_the_chat(fresh_db):
    from unittest.mock import patch
    from agents import executor
    cid = executor.record_exchange(AGENT, "global", "u1", "admin", "q" * 50_000, "a" * 50_000)
    assert [len(t["content"]) for t in executor.get_conversation_turns(cid)] == [executor.MAX_STORED_TURN_CHARS] * 2
    with patch.object(executor, "get_or_create_conversation", side_effect=RuntimeError("disk full")):
        assert executor.record_exchange(AGENT, "global", "u1", "admin", "q", "a") is None
    assert executor.record_exchange(AGENT, "global", "u1", "admin", "q", "   ") is None       # nothing to store


# ── Retention and clearing ────────────────────────────────────────────────────

def _age(conversation_id, updated_at):
    from core.database import get_db
    with get_db() as conn:
        conn.execute("UPDATE agent_conversations SET updated_at=? WHERE id=?", (updated_at, conversation_id))


def _count(table="agent_conversations"):
    from core.database import get_db
    with get_db() as conn:
        return conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]


def test_old_conversations_are_deleted_with_their_turns_and_recent_ones_stay(fresh_db):
    from agents.executor import purge_old_conversations
    old_sqlite = _store("global", "old-1", [("user", "a"), ("assistant", "b")])
    old_iso = _store("global", "old-2", [("user", "c"), ("assistant", "d")])
    recent = _store("global", "new-1", [("user", "e"), ("assistant", "f")])
    _age(old_sqlite, "2026-01-01 00:00:00")                 # SQLite's own format
    _age(old_iso, "2026-01-01T00:00:00.000000+00:00")       # Python's isoformat, as the app writes it
    assert purge_old_conversations(30) == 2
    assert _count() == 1 and _count("agent_conversation_turns") == 2
    from agents.executor import get_conversation_turns
    assert [t["content"] for t in get_conversation_turns(recent)] == ["e", "f"]


def test_retention_zero_keeps_everything(fresh_db):
    from agents.executor import purge_old_conversations
    _age(_store("global", "ancient", [("user", "a")]), "2020-01-01 00:00:00")
    assert purge_old_conversations(0) == 0
    assert _count() == 1


def test_the_setting_is_read_safely(fresh_db, monkeypatch):
    from types import SimpleNamespace
    from agents import executor
    for raw, expected in ((90, 90), (0, 0), (-5, 0), ("x", 0), (None, 0), (999999, 3650)):
        monkeypatch.setattr(executor, "get_settings", lambda raw=raw: SimpleNamespace(CONVERSATION_RETENTION_DAYS=raw))
        assert executor.retention_days() == expected, raw


def test_the_nightly_job_uses_the_setting(fresh_db, monkeypatch):
    from types import SimpleNamespace
    from agents import executor
    from workflows import scheduler
    _age(_store("global", "stale", [("user", "a")]), "2020-01-01 00:00:00")
    monkeypatch.setattr(executor, "get_settings", lambda: SimpleNamespace(CONVERSATION_RETENTION_DAYS=0))
    scheduler._run_conversation_purge_job()
    assert _count() == 1                                    # 0 = keep
    monkeypatch.setattr(executor, "get_settings", lambda: SimpleNamespace(CONVERSATION_RETENTION_DAYS=30))
    scheduler._run_conversation_purge_job()
    assert _count() == 0


def test_clear_deletes_only_my_chats_with_that_agent_in_that_namespace(client, auth_headers):
    _chat(client, auth_headers, "mine")
    other = _login(client, "second-admin", "operator")
    _chat(client, other, "theirs")
    _store("acme", "mine-acme", [("user", "x")], "admin")
    assert _count() == 3

    resp = client.delete(f"/api/v1/agents/{AGENT}/conversations?namespace=global", headers=auth_headers)
    assert resp.status_code == 200 and resp.json == {"deleted": 1}
    assert _turns(client, auth_headers)["turns"] == []
    assert [t["content"] for t in _turns(client, other)["turns"]] == ["theirs", "Hello world"]     # someone else's chat stays
    assert _count() == 2                                                                              # and so does my acme one


def test_clearing_is_audited_and_needs_a_login(client, auth_headers):
    assert client.delete(f"/api/v1/agents/{AGENT}/conversations").status_code == 401
    _chat(client, auth_headers, "to clear")
    client.delete(f"/api/v1/agents/{AGENT}/conversations?namespace=global", headers=auth_headers)
    from core.database import get_db
    with get_db() as conn:
        row = conn.execute("SELECT username, detail FROM auth_events WHERE event_type='conversation_cleared'").fetchone()
    assert row["username"] == "admin" and '"conversations": 1' in row["detail"]


def test_a_client_can_only_clear_its_own_namespace(client):
    headers = _login(client, "acme-client", "client", "acme")
    _store("acme", "a", [("user", "keep? no")], "acme-client")
    _store("other", "b", [("user", "must stay")], "acme-client")       # same name, other namespace: not reachable by a client
    client.delete(f"/api/v1/agents/{AGENT}/conversations?namespace=other", headers=headers)       # asks for "other", gets "acme"
    from core.database import get_db
    with get_db() as conn:
        left = [r["namespace"] for r in conn.execute("SELECT namespace FROM agent_conversations").fetchall()]
    assert left == ["other"]
