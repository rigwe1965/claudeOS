"""Approvals page: what agents want to do outside FacykeOS, waiting for a person to say yes or no.

Admin and operator only (the API enforces it; the nav hides the page from everyone else). Each request shows exactly what would
run. Everything in a request (tool name, agent name, the input, the connector's answer) came from an agent or an outside server,
so it is untrusted text: it is shown with st.text and st.code, never as Markdown or HTML.
"""
from __future__ import annotations

import json

import streamlit as st

_STATUS = {"pending": "Waiting", "executing": "Running", "executed": "Done", "failed": "Failed", "denied": "Denied", "expired": "Expired"}


def _one(api_post, a: dict, can_decide: bool) -> None:
    aid = a["id"]
    st.text(f"{a['tool_name']}   ·   client: {a['namespace']}   ·   agent: {a['agent_name'] or '(unknown)'}")
    st.caption(f"Asked {a['requested_at']}  ·  expires {a['expires_at']}  ·  status: {_STATUS.get(a['status'], a['status'])}")
    if a.get("server") == "@reports" and isinstance(a.get("tool_input"), dict):      # a client report: show the email as the client will read it
        ti = a["tool_input"]
        st.markdown("**This email will be sent once, exactly as shown**")
        st.text(f"To: {ti.get('to', '')}")
        st.text(f"Subject: {ti.get('subject', '')}")
        st.code(str(ti.get("body", "")), language="text", wrap_lines=True)
    else:
        st.markdown("**Exactly what would run**")
        st.code(json.dumps(a["tool_input"], indent=2, ensure_ascii=False), language="json", wrap_lines=True)
    st.text("Input hash (SHA-256): " + a["input_hash"])
    if a["status"] != "pending":
        who = f"{a['decided_by']} at {a['decided_at']}" if a["decided_by"] else ""
        st.text((f"Decided by {who}. " if who else "") + (f"Note: {a['decision_note']}" if a["decision_note"] else ""))
        if a["result_text"]:
            with st.expander("What the connector answered"):
                st.code(a["result_text"], language="text", wrap_lines=True)
        return
    if not can_decide:
        st.caption("You can look but not decide.")
        return
    note = st.text_input("Note (optional)", max_chars=500, key=f"appr_note_{aid}")
    c1, c2, _ = st.columns([1, 1, 4])
    if c1.button("Send it once" if a.get("server") == "@reports" else "Approve and run it once", type="primary", key=f"appr_yes_{aid}"):
        res = api_post(f"/approvals/{aid}/approve", {"input_hash": a["input_hash"], "note": note}, timeout=90)
        if res:
            st.toast("Done" if res.get("status") == "executed" else f"Result: {_STATUS.get(res.get('status'), res.get('status'))}")
            st.rerun()
        else:
            st.error("Could not approve it. It may have been decided by someone else, or it expired: reload the page.")
    if c2.button("Deny", key=f"appr_no_{aid}"):
        if api_post(f"/approvals/{aid}/deny", {"note": note}):
            st.toast("Denied")
            st.rerun()
        else:
            st.error("Could not deny it. Reload the page.")


def render(api_get, api_post, bulk_delete=None):
    st.title("Approvals")
    st.caption("Actions that agents asked to take outside FacykeOS. Nothing runs until you approve it, and an approved action runs "
               "once, exactly as shown. Unanswered requests expire.")
    role = st.session_state.get("user_role", "viewer")
    if role not in ("admin", "operator"):
        st.error("This page is for admins and operators.")
        return
    data = api_get("/approvals?limit=200", timeout=20)
    if data is None:
        st.error("Could not load the approvals. Is the API running?")
        return
    counts = data.get("counts", {})
    c = st.columns(5)
    c[0].metric("Waiting", counts.get("pending", 0))
    c[1].metric("Done", counts.get("executed", 0))
    c[2].metric("Failed", counts.get("failed", 0))
    c[3].metric("Denied", counts.get("denied", 0))
    c[4].metric("Expired", counts.get("expired", 0))

    rows = data.get("approvals", [])
    waiting = [a for a in rows if a["status"] in ("pending", "executing")]
    history = [a for a in rows if a["status"] not in ("pending", "executing")]
    st.subheader(f"Waiting for you ({len(waiting)})")
    if not waiting:
        st.info("Nothing is waiting. Write actions appear here when an agent asks for one "
                "(connectors with access \"write\", see docs/CONNECTORS.md).")
    for a in waiting:
        with st.container(border=True):
            _one(api_post, a, can_decide=True)
    if history:
        st.subheader("History")
        for a in history[:50]:
            with st.expander(f"{_STATUS.get(a['status'], a['status'])} · {a['tool_name']} · {a['namespace']} · {a['requested_at']}"):
                _one(api_post, a, can_decide=False)
