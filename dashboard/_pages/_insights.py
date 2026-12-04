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
    if i.get("proposal_id"):
        st.text("A proposed fix is on the Approvals page. Nothing runs until a person approves it there.")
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


_KIND = {
    "ticket_overdue": "Tickets past their deadline", "ticket_stale": "Tickets untouched for days", "workflow_failing": "Workflows that keep failing",
    "agent_errors": "Agents failing often", "agent_quality": "Agents with low answer quality", "approval_expiring": "Agent actions about to expire",
}


def _preferences(api_get, api_post) -> None:
    """Per-client goal and preferences. They only change what Cortex raises and how it is worded: nothing here acts on a client."""
    data = api_get("/cortex/profiles", timeout=20)
    if not data or not data.get("profiles"):
        st.caption("No clients to set up yet.")
        return
    kinds, sevs, cap = data["kinds"], data["severities"], data.get("goals_cap", 500)
    sug = (api_get("/cortex/suggestions", timeout=20) or {}).get("suggestions", [])
    for s in sug:
        st.info(f"{s['namespace']}: {s['text']}")
    by_slug = {p["namespace"]: p for p in data["profiles"]}
    slug = st.selectbox("Client", list(by_slug), format_func=lambda k: by_slug[k].get("display_name") or k, key="cx_pref_client")
    p = by_slug[slug]
    goals = st.text_area("What matters most to this client", value=p["goals"], max_chars=cap, key=f"cx_goals_{slug}",
                         help="Plain text. Cortex uses it to explain why a problem matters. It is never run as an instruction.")
    muted = st.multiselect("Do not raise these for this client", kinds, default=p["muted_kinds"], format_func=lambda k: _KIND.get(k, k),
                           key=f"cx_muted_{slug}")
    sev = st.selectbox("Raise problems of this level and above", sevs, index=sevs.index(p["min_severity"]),
                       format_func=lambda k: {"low": "Everything (low and above)", "medium": "Medium and high only", "high": "High only"}[k],
                       key=f"cx_sev_{slug}")
    if st.button("Save preferences", key=f"cx_save_{slug}"):
        if api_post(f"/cortex/profiles/{slug}", {"goals": goals, "muted_kinds": muted, "min_severity": sev}, timeout=20, method="PUT"):
            st.toast("Saved.")
            st.rerun()
        else:
            st.error("Could not save. Reload the page.")


def _autonomy(api_get, api_post, role: str) -> None:
    """Phase 5. What Cortex did on its own (with Undo), and which clients have earned the right. Off unless an admin switched it on."""
    data = api_get("/cortex/autonomy", timeout=20)
    if not isinstance(data, dict) or "clients" not in data or "actions" not in data:
        st.caption("Could not load this section.")
        return
    st.caption("Cortex acts alone only if the server switch is on, the client is opted in below, and people approved at least "
               f"{data.get('needed', 5)} of its past proposals for that client (about {round(data.get('min_share', 0.9) * 100)}% yes, no recent no). "
               "The only action is pausing a workflow that keeps failing. Every action is listed here and can be undone.")
    st.text("Autonomy switch on the server: " + ("ON" if data.get("enabled") else "off (CORTEX_AUTONOMY)"))
    for a in data["actions"]:
        undone = f"  ·  undone by {a['undone_by']}" if a["undone_at"] else ""
        st.text(f"{a['acted_at']}  ·  {a['namespace']}  ·  paused {a['target']}{undone}")
        if not a["undone_at"] and st.button("Undo: switch it back on", key=f"auto_undo_{a['id']}"):
            if api_post(f"/cortex/autonomy/{a['id']}/undo", {}):
                st.toast("Switched back on")
                st.rerun()
            else:
                st.error("Could not undo it. Reload the page.")
    if not data["actions"]:
        st.caption("Cortex has not acted on its own yet.")
    if not data["clients"]:
        st.caption("No client has any approved or denied Cortex proposal yet, so none can earn this.")
    for c in data["clients"]:
        line = f"{c['namespace']}: {c['approved']} approved, {c['denied']} denied  ·  " + ("earned" if c["earned"] else "not earned yet")
        if role != "admin":
            st.text(line + ("  ·  opted in" if c["opted_in"] else ""))
            continue
        want = st.checkbox(line + "  ·  let Cortex pause failing workflows alone", value=c["opted_in"], key=f"auto_{c['namespace']}",
                           disabled=not c["earned"] and not c["opted_in"])
        if want != c["opted_in"]:
            if api_post(f"/cortex/autonomy/{c['namespace']}", {"pause_workflow": want}, timeout=20, method="PUT"):
                st.rerun()
            else:
                st.error("Could not change it. It may not be earned yet, or you are not an admin.")


def _health(api_get) -> None:
    """Is Cortex working, what did it queue and how did people decide, and how close is each client to earning autonomy. Read-only."""
    h = api_get("/cortex/health", timeout=20)
    if not isinstance(h, dict) or "state" not in h:
        st.caption("Could not load this section.")
        return
    mark = {"ok": "OK", "off": "OFF", "waiting": "WAITING", "degraded": "PARTIAL", "stalled": "STALLED"}.get(h["state"], h["state"])
    st.text(f"{mark}: {h.get('message', '')}")
    sw = h.get("switches") or {}
    st.text("Switches: " + ", ".join(f"{k} {'on' if v else 'off'}" for k, v in sw.items()))
    last = h.get("last_cycle")
    if last and last.get("minutes_ago") is not None:
        st.text(f"Last look: {last['minutes_ago']} min ago (every {last.get('interval_min', '?')} min), {last.get('signals', 0)} signals.")
    p = h.get("proposals") or {}
    st.text(f"Last {h.get('window_days', 30)} days: {sum((h.get('insights') or {}).values())} insights, "
            f"{p.get('waiting', 0)} requests waiting, {p.get('approved', 0)} approved, {p.get('denied', 0)} denied, {p.get('expired', 0)} expired; "
            f"Cortex acted alone {(h.get('autonomous') or {}).get('acted', 0)} times ({(h.get('autonomous') or {}).get('undone', 0)} undone).")
    needed = h.get("needed", 5)
    for c in h.get("clients") or []:
        st.progress(min(1.0, c.get("approved", 0) / needed), text=f"{c.get('namespace')}: {c.get('approved', 0)} of {needed} approvals toward autonomy"
                    + ("  (earned)" if c.get("earned") else ""))
    if not h.get("clients"):
        st.caption("No client has an approved or denied Cortex request yet.")


def render(api_get, api_post, bulk_delete=None):
    st.title("Insights")
    st.caption("Problems Cortex noticed in your data, with a suggested next step. Cortex recommends, and an admin can let it pause a failing workflow alone (see below): nothing here runs "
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

    with st.expander("Cortex health"):
        _health(api_get)

    with st.expander("Client goals and preferences"):
        _preferences(api_get, api_post)

    with st.expander("Autonomy: what Cortex did on its own"):
        _autonomy(api_get, api_post, role)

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
