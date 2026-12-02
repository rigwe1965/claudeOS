"""The Approvals page: shows what would run, sends the reviewed hash when approving, hides decisions from the wrong roles and
keeps agent- and server-supplied text out of Markdown/HTML. Streamlit AppTest with fake api functions (no server)."""
import pytest

pytest.importorskip("streamlit.testing.v1")
from streamlit.testing.v1 import AppTest  # noqa: E402

TIMEOUT = 20
HASH = "ab" * 32      # also defined inside _page: AppTest runs that function on its own


def _page():
    import streamlit as st
    from dashboard._pages import _approvals

    HASH = "ab" * 32
    HOSTILE = "<img src=x onerror=alert(1)> [click](http://evil.example)"
    ROWS = [
        {"id": "1" * 36, "namespace": "acme", "agent_name": HOSTILE, "run_id": "r1", "tool_name": "mcp_crm_update_contact",
         "server": "crm", "tool": "update_contact", "tool_input": {"id": 7, "note": HOSTILE}, "input_hash": HASH, "status": "pending",
         "requested_at": "2026-12-02T10:00:00Z", "expires_at": "2026-12-03T10:00:00Z", "decided_by": "", "decided_at": "",
         "decision_note": "", "result_text": ""},
        {"id": "2" * 36, "namespace": "acme", "agent_name": "support", "run_id": "r2", "tool_name": "mcp_crm_delete_contact",
         "server": "crm", "tool": "delete_contact", "tool_input": {"id": 9}, "input_hash": "cd" * 32, "status": "denied",
         "requested_at": "2026-12-01T10:00:00Z", "expires_at": "2026-12-02T10:00:00Z", "decided_by": "admin",
         "decided_at": "2026-12-01T11:00:00Z", "decision_note": "no", "result_text": ""},
    ]

    def api_get(path, timeout=3):
        return {"approvals": ROWS, "counts": {"pending": 1, "denied": 1}, "ttl_hours": 24}

    def api_post(path, data=None, timeout=5, method="POST"):
        st.session_state.setdefault("_calls", []).append((method, path, data))
        return {"status": "executed"}

    _approvals.render(api_get, api_post)


def _run(role):
    at = AppTest.from_function(_page, default_timeout=TIMEOUT)
    at.session_state["user_role"] = role
    return at.run()


def test_admin_sees_the_waiting_request_and_history():
    at = _run("admin")
    assert not at.exception
    assert [m.value for m in at.metric][:2] == ["1", "0"]
    labels = [b.label for b in at.button]
    assert "Approve and run it once" in labels and "Deny" in labels
    assert any("mcp_crm_update_contact" in t.value for t in at.text)
    assert any(e.label.startswith("Denied") for e in at.expander)


def test_approving_sends_the_hash_that_was_shown():
    at = _run("operator")
    next(b for b in at.button if b.label == "Approve and run it once").click()
    at.run()
    assert not at.exception
    method, path, data = at.session_state["_calls"][0]
    assert (method, path) == ("POST", "/approvals/" + "1" * 36 + "/approve")
    assert data["input_hash"] == HASH


def test_denying_posts_to_deny():
    at = _run("admin")
    next(b for b in at.button if b.label == "Deny").click()
    at.run()
    assert at.session_state["_calls"][0][1] == "/approvals/" + "1" * 36 + "/deny"


@pytest.mark.parametrize("role", ["client", "viewer", "staff"])
def test_other_roles_get_no_buttons(role):
    at = _run(role)
    assert not at.exception
    assert [b.label for b in at.button] == []
    assert any("admins and operators" in e.value for e in at.error)


def test_hostile_text_is_never_rendered_as_markdown_or_html():
    at = _run("admin")
    assert not any("onerror" in m.value for m in at.markdown)
    assert any("onerror" in t.value for t in at.text) or any("onerror" in c.value for c in at.code)
