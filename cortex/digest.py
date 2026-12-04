"""Digest: one short email a day with what Cortex noticed. Off unless CORTEX_DIGEST=true (and Cortex itself must be on).

Guarantees (each has a test in tests/test_cortex_phase2.py):
  * The email carries counts per client and a generic label per kind of problem. It never carries ticket titles, details, the
    model's text or any other free text from the database, so no client data leaves FacykeOS by mail and nothing in the data can
    shape the message. The person signs in and opens Insights for the specifics (the same rule as the approval notice).
  * Only insights at or above CORTEX_DIGEST_MIN_SEVERITY (default high) that are still `new` and not yet mentioned.
  * An insight is marked as mentioned only after the mail server accepted the message. No SMTP, or a failed send: nothing is
    marked, so the next digest still carries it. Nothing is ever sent when there is nothing to say.
  * It reads and marks Cortex's own rows only. It does not touch tickets, agents, workflows or approvals.

Activity notice (off unless CORTEX_ENABLED and CORTEX_NOTIFY are true): right after a cycle that queued a request for a person or
acted on its own, ONE short mail says how many, with the same rules (counts only, no free text, best effort, never raises, nothing
when there is nothing to say). It is sent to the same recipient as the digest. Tests: tests/test_cortex_phase6.py.
"""
from __future__ import annotations

import html
import logging
import os
from collections import Counter, defaultdict

from core.database import get_db
from cortex import brain

logger = logging.getLogger("claudeos.cortex")

SEVERITY_ORDER = ("high", "medium", "low")
MAX_CLIENTS_LISTED = 20

KIND_LABEL = {
    "ticket_overdue": ("ticket past its deadline", "tickets past their deadline"),
    "ticket_stale": ("ticket untouched for days", "tickets untouched for days"),
    "workflow_failing": ("workflow keeps failing", "workflows keep failing"),
    "agent_errors": ("agent failing often", "agents failing often"),
    "agent_quality": ("agent with low answer quality", "agents with low answer quality"),
    "approval_expiring": ("agent action about to expire", "agent actions about to expire"),
}


def enabled() -> bool:
    return brain.enabled() and brain._flag(brain._env("CORTEX_DIGEST", "false"))


def notice_enabled() -> bool:
    return brain.enabled() and brain._flag(brain._env("CORTEX_NOTIFY", "false"))


def hour() -> int:
    return brain._int(brain._env("CORTEX_DIGEST_HOUR", "8"), 8, 0, 23)


def min_severity() -> str:
    value = brain._env("CORTEX_DIGEST_MIN_SEVERITY", "high").strip().lower()
    return value if value in SEVERITY_ORDER else "high"


def recipient() -> str:
    return brain._env("CORTEX_DIGEST_EMAIL", "").strip() or brain._env("NOTIFY_EMAIL", "").strip()


def _severities() -> tuple[str, ...]:
    return SEVERITY_ORDER[: SEVERITY_ORDER.index(min_severity()) + 1]


def _pending(conn) -> list[dict]:
    marks = ",".join("?" for _ in _severities())
    rows = conn.execute(
        f"SELECT id, namespace, kind FROM cortex_insights WHERE status='new' AND digested_at='' AND severity IN ({marks}) "
        "ORDER BY created_at LIMIT 1000", _severities()).fetchall()
    return [dict(r) for r in rows]


def _label(kind: str, n: int) -> str:
    one, many = KIND_LABEL.get(kind, ("problem", "problems"))
    return f"{n} {one if n == 1 else many}"


def compose(rows: list[dict]) -> tuple[str, str, str]:
    """(subject, plain text, html) from insight rows. Only counts and fixed labels: no free text from the database."""
    per_client: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        per_client[r["namespace"]][r["kind"]] += 1
    clients = sorted(per_client, key=lambda c: (-sum(per_client[c].values()), c))
    lines = []
    for ns in clients[:MAX_CLIENTS_LISTED]:
        parts = ", ".join(_label(k, n) for k, n in sorted(per_client[ns].items()))
        lines.append((" ".join(ns.split())[:60], parts))
    more = len(clients) - MAX_CLIENTS_LISTED
    total = len(rows)
    subject = f"[FacykeOS] {total} thing{'s' if total != 1 else ''} need{'' if total != 1 else 's'} a look"
    text = [f"Cortex noticed {total} new problem{'s' if total != 1 else ''}. Nothing was changed.", ""]
    text += [f"- {ns}: {parts}" for ns, parts in lines]
    if more > 0:
        text.append(f"- and {more} more client{'s' if more != 1 else ''}")
    text += ["", "Sign in to FacykeOS and open Insights for the details and what to do next."]
    items = "".join(f"<li><strong>{html.escape(ns)}</strong>: {html.escape(parts)}</li>" for ns, parts in lines)
    if more > 0:
        items += f"<li>and {more} more client{'s' if more != 1 else ''}</li>"
    body = (f"<p>Cortex noticed {total} new problem{'s' if total != 1 else ''}. Nothing was changed.</p><ul>{items}</ul>"
            "<p>Sign in to FacykeOS and open <strong>Insights</strong> for the details and what to do next.</p>")
    return subject, "\n".join(text), body


def run_digest(dry_run: bool = False) -> dict:
    """Build today's digest and send it. Returns a summary. With dry_run nothing is sent or marked."""
    if not enabled():
        return {"sent": False, "reason": "The digest is off (set CORTEX_ENABLED=true and CORTEX_DIGEST=true)."}
    with get_db() as conn:
        rows = _pending(conn)
    if not rows:
        return {"sent": False, "reason": "Nothing new to report.", "insights": 0}
    subject, text, body_html = compose(rows)
    to = recipient()
    if dry_run:
        return {"sent": False, "dry_run": True, "insights": len(rows), "to": to, "subject": subject, "text": text}
    if not to:
        logger.warning("CORTEX_DIGEST is on but neither CORTEX_DIGEST_EMAIL nor NOTIFY_EMAIL is set")
        return {"sent": False, "reason": "No recipient: set CORTEX_DIGEST_EMAIL or NOTIFY_EMAIL.", "insights": len(rows)}
    from core.notifications import _base_template, send_email
    ok = send_email(to, subject, _base_template(title="Cortex noticed something", body=body_html))
    if not ok:
        return {"sent": False, "reason": "The mail server did not accept it; it will be tried again next time.", "insights": len(rows)}
    stamp = brain._stamp(brain._now())
    with get_db() as conn:
        conn.executemany("UPDATE cortex_insights SET digested_at=? WHERE id=? AND digested_at=''", [(stamp, r["id"]) for r in rows])
    return {"sent": True, "insights": len(rows), "to": to, "subject": subject}


def send_activity_notice(acted: int, proposed: int) -> bool:
    """Tell the owner, once per cycle, that Cortex queued requests for a person and/or acted alone. Counts only. Never raises.
    Returns True only if the mail server accepted it."""
    try:
        if not notice_enabled() or (acted <= 0 and proposed <= 0):
            return False
        to = recipient()
        if not to:
            logger.warning("CORTEX_NOTIFY is on but neither CORTEX_DIGEST_EMAIL nor NOTIFY_EMAIL is set")
            return False
        lines = []
        if proposed > 0:
            lines.append(f"{proposed} request{'s' if proposed != 1 else ''} waiting for you to approve or deny on the Approvals page.")
        if acted > 0:
            lines.append(f"{acted} action{'s' if acted != 1 else ''} taken by Cortex on its own (a failing workflow was paused). "
                         "Each can be undone on the Insights page.")
        subject = "[FacykeOS] Cortex needs you" if proposed > 0 else "[FacykeOS] Cortex acted on its own"
        body = "".join(f"<p>{html.escape(line)}</p>" for line in lines) + "<p>Sign in to FacykeOS for the details.</p>"
        from core.notifications import _base_template, send_email
        return bool(send_email(to, subject, _base_template(title="Cortex activity", body=body)))
    except Exception as exc:
        logger.warning("Cortex activity notice failed: %s", exc)
        return False
