"""Client profiles: what each client cares about, and what people actually do with insights. Phase 3 of Cortex.

Two kinds of memory:
  * Said: a person writes a goal for a client, mutes insight types for it, or sets a minimum severity. Cortex follows that exactly.
  * Done: how often people acknowledged ("I am on it") versus dismissed ("not a problem") each type of insight per client. Cortex uses
    this for two things only: to put the type people act on first among insights of EQUAL severity, and to SUGGEST muting a type that
    is nearly always dismissed. It never changes a setting by itself, and severity always ranks first.

Everything is scoped to one client. Nothing here calls a model, sends anything or changes anything outside the profile table.
Goal text is written by a signed-in admin or operator, is capped, and is only ever given to the model as labelled data.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from core.auth import audit_log
from core.database import get_db

KINDS = ("ticket_overdue", "ticket_stale", "workflow_failing", "agent_errors", "agent_quality", "approval_expiring")
SEVERITIES = ("low", "medium", "high")
GOALS_CAP = 500
MIN_DECISIONS = 5          # a suggestion needs at least this many answered insights of one type
DISMISS_SHARE = 0.8        # ... and at least this share of them dismissed


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean_goals(text) -> str:
    """Plain, single-paragraph, capped. Control characters and runs of whitespace are removed."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or ""))
    return re.sub(r"\s{2,}", " ", text).strip()[:GOALS_CAP]


def _default(namespace: str) -> dict:
    return {"namespace": namespace, "goals": "", "muted_kinds": [], "min_severity": "low", "updated_at": "", "updated_by": "", "set": False}


def _row(r) -> dict:
    try:
        muted = [k for k in json.loads(r["muted_kinds"]) if k in KINDS]
    except (ValueError, TypeError):
        muted = []
    sev = r["min_severity"] if r["min_severity"] in SEVERITIES else "low"
    return {"namespace": r["namespace"], "goals": r["goals"], "muted_kinds": muted, "min_severity": sev,
            "updated_at": r["updated_at"], "updated_by": r["updated_by"], "set": True}


def load_all() -> dict[str, dict]:
    with get_db() as conn:
        return {r["namespace"]: _row(r) for r in conn.execute("SELECT * FROM cortex_client_profile").fetchall()}


def get(namespace: str) -> dict:
    return load_all().get(namespace) or _default(namespace)


def list_clients() -> list[dict]:
    """Every enabled client with its profile (defaults for the ones nobody has set up), so a page can show them all."""
    saved = load_all()
    with get_db() as conn:
        rows = conn.execute("SELECT slug, display_name FROM namespaces WHERE enabled = 1 ORDER BY display_name").fetchall()
    return [{**(saved.get(r["slug"]) or _default(r["slug"])), "display_name": r["display_name"]} for r in rows]


def set_profile(namespace: str, goals, muted_kinds, min_severity: str, username: str) -> dict | None:
    """Save a client's profile. Returns it, or None if the client does not exist. Raises ValueError for bad values.
    A profile with nothing in it is removed, so 'no preferences' costs no row."""
    muted = list(dict.fromkeys(muted_kinds or []))
    if not all(isinstance(k, str) and k in KINDS for k in muted):
        raise ValueError("muted_kinds must be a list of known insight types")
    if min_severity not in SEVERITIES:
        raise ValueError("min_severity must be low, medium or high")
    goals = clean_goals(goals)
    with get_db() as conn:
        if not conn.execute("SELECT 1 FROM namespaces WHERE slug = ?", (namespace,)).fetchone():
            return None
        if not goals and not muted and min_severity == "low":
            conn.execute("DELETE FROM cortex_client_profile WHERE namespace = ?", (namespace,))
        else:
            conn.execute(
                "INSERT INTO cortex_client_profile(namespace, goals, muted_kinds, min_severity, updated_at, updated_by) VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(namespace) DO UPDATE SET goals=excluded.goals, muted_kinds=excluded.muted_kinds, "
                "min_severity=excluded.min_severity, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
                (namespace, goals, json.dumps(muted), min_severity, _now(), username))
    audit_log("cortex_profile_set", username=username, namespace=namespace,
              detail={"muted": muted, "min_severity": min_severity, "has_goals": bool(goals)})
    return get(namespace)


def allowed(signal: dict, profiles: dict[str, dict]) -> bool:
    """False if this client's profile says Cortex should not raise this signal."""
    p = profiles.get(signal["namespace"])
    if not p:
        return True
    if signal["kind"] in p["muted_kinds"]:
        return False
    rank = {"high": 0, "medium": 1, "low": 2}
    return rank.get(signal["severity"], 1) <= rank[p["min_severity"]]


def behaviour() -> dict[tuple[str, str], tuple[int, int]]:
    """{(client, kind): (acknowledged, dismissed)}: what people chose, counted from the insights they answered."""
    with get_db() as conn:
        rows = conn.execute("SELECT namespace, kind, decision, COUNT(*) AS n FROM cortex_insights "
                            "WHERE decision IN ('acknowledged','dismissed') GROUP BY namespace, kind, decision").fetchall()
    out: dict[tuple[str, str], list[int]] = {}
    for r in rows:
        out.setdefault((r["namespace"], r["kind"]), [0, 0])[0 if r["decision"] == "acknowledged" else 1] = r["n"]
    return {k: (v[0], v[1]) for k, v in out.items()}


def act_rate(stats: dict, namespace: str, kind: str) -> float:
    """How often people act on this type for this client, smoothed so one answer does not decide (0.5 when nothing is known)."""
    acked, dismissed = stats.get((namespace, kind), (0, 0))
    return (acked + 1) / (acked + dismissed + 2)


def suggestions() -> list[dict]:
    """Types that people nearly always dismiss for a client, with a prompt to mute them. Fixed wording: no client text."""
    from cortex.digest import KIND_LABEL
    profiles = load_all()
    out = []
    for (ns, kind), (acked, dismissed) in sorted(behaviour().items()):
        total = acked + dismissed
        if total < MIN_DECISIONS or dismissed / total < DISMISS_SHARE or kind in (profiles.get(ns) or {}).get("muted_kinds", []):
            continue
        label = KIND_LABEL.get(kind, ("problem", "problems"))[1]
        out.append({"namespace": ns, "kind": kind, "dismissed": dismissed, "total": total,
                    "text": f"{dismissed} of {total} \"{label}\" insights for this client were dismissed. Mute this type for them?"})
    return out
