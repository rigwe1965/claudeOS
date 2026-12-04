"""Insights page: what Cortex noticed, newest and most serious first, and a way to answer each one.

Admin and operator only (the API enforces it; the nav hides the page from everyone else). Cortex only recommends: nothing on this
page runs an agent, sends a message or changes a ticket. "Seen" and "Not a problem" only change the insight itself.
Every title, detail and explanation came from the database or a model, so it is untrusted text: shown with st.text and
st.caption, never as Markdown or HTML.
"""
from __future__ import annotations

import streamlit as st

_SEVERITY = {"high": "HIGH", "medium": "MEDIUM", "low": "LOW"}


def _one(api_post, i: dict, can_decide: bool) -> None:
    iid = i["id"]
    st.text(f"{_SEVERITY.get(i['severity'], i['severity'].upper())}   ·   client: {i['namespace']}")
    st.text(i["title"])
    st.caption(i["detail"])
    if i["why"]:
        st.text("Why it matters: " + i["why"])
    if i["next_step"]:
        st.text("Suggested next step: " + i["next_step"])
    st.caption(f"First noticed {i['created_at']}  ·  status: {i['status']}"
               + ("  ·  explained by the model" if i["source"] == "llm" else ""))
    if not can_decide or i["status"] not in ("new", "acknowledged"):
        return
    c1, c2, _ = st.columns([1, 1, 4])
    if i["status"] == "new" and c1.button("Seen, I am on it", key=f"cx_ack_{iid}"):
        if api_post(f"/cortex/insights/{iid}/acknowledge", {}):
            st.rerun()
        else:
            st.error("Could not update it. Reload the page.")
    if c2.button("Not a problem", key=f"cx_dis_{iid}"):
        if api_post(f"/cortex/insights/{iid}/dismiss", {}):
            st.toast("Dismissed. It stays quiet for a while unless it comes back.")
            st.rerun()
        else:
            st.error("Could not update it. Reload the page.")


def render(api_get, api_post, bulk_delete=None):
    st.title("Insights")
    st.caption("Problems Cortex noticed in your data, with a suggested next step. Cortex only recommends: nothing here runs "
               "an agent, sends a message or changes a ticket.")
    role = st.session_state.get("user_role", "viewer")
    if role not in ("admin", "operator"):
        st.error("This page is for admins and operators.")
        return
    status = api_get("/cortex/status", timeout=20)
    data = api_get("/cortex/insights?limit=200", timeout=20)
    if status is None or data is None:
        st.error("Could not load the insights. Is the API running?")
        return
    if not status.get("enabled"):
        st.info("Cortex is switched off, so nothing new is being noticed. Turn it on with CORTEX_ENABLED=true "
                "(see docs/CORTEX.md). Anything it noticed earlier is shown below.")
    counts = status.get("insights", {})
    c = st.columns(4)
    c[0].metric("New", counts.get("new", 0))
    c[1].metric("Seen", counts.get("acknowledged", 0))
    c[2].metric("Dismissed", counts.get("dismissed", 0))
    c[3].metric("Resolved", counts.get("resolved", 0))
    last = status.get("last_cycle")
    st.caption("Last look: " + (f"{last['started_at']}, {last['signals']} things checked" if last else "never")
               + f"  ·  model explanations today: {status.get('llm_calls_today', 0)} of {status.get('llm_calls_limit', 0)}"
               + f"  ·  daily email: {'on' if status.get('digest') else 'off'}")

    rows = data.get("insights", [])
    open_rows = [i for i in rows if i["status"] in ("new", "acknowledged")]
    closed = [i for i in rows if i["status"] not in ("new", "acknowledged")]
    st.subheader(f"Needs a look ({len(open_rows)})")
    if not open_rows:
        st.info("Nothing needs a look right now.")
    for i in open_rows:
        with st.container(border=True):
            _one(api_post, i, can_decide=True)
    if closed:
        st.subheader("History")
        for i in closed[:50]:
            with st.expander(f"{i['status'].capitalize()} · {i['kind']} · {i['namespace']} · {i['created_at']}"):
                _one(api_post, i, can_decide=False)

    if role == "admin":
        with st.expander("Admin: preview what Cortex would say now"):
            st.caption("A dry run: nothing is saved, no model is called and no email is sent.")
            if st.button("Preview", key="cx_preview"):
                res = api_post("/cortex/run", {"dry_run": True}, timeout=60)
                if res is None:
                    st.error("The preview failed.")
                else:
                    st.text(f"{res.get('signals', 0)} things checked, {len(res.get('insights', []))} would be reported.")
                    for i in res.get("insights", []):
                        st.text(f"[{i['severity']}] {i['namespace']}: {i['title']}")
