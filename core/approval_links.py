"""Approve or deny from an email link (OFF unless APPROVAL_EMAIL_LINKS=true; needs APPROVALS_NOTIFY and APPROVAL_LINK_BASE_URL).

The "waiting for approval" email may carry a link. Rules that keep it safe (each has a test):
  * Opening the link (GET) never decides anything. It shows the exact input and two buttons, so a mail scanner, a link
    preview or a prefetch cannot approve. Only the button (POST) decides.
  * The link is a signed token (HMAC of CLAUDEOS_SECRET_KEY) bound to the approval id, the hash of the input that was
    requested, and the expiry. A changed input, another request, a forged or an expired token is refused. No table.
  * Single use comes from approvals.decide(): only a still-pending request can be decided, once.
  * The decision is audited as "email-link (<recipient>)" with the caller's address. The email itself still carries no input.
  * The link works only for as long as the request is approvable (APPROVALS_TTL_H), and at most 7 days.
Anyone who holds the link can decide that one request, like anyone who can read the owner's inbox. Leave the flag off if that is
not acceptable.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import time

logger = logging.getLogger("claudeos.approval_links")

MAX_LINK_S = 7 * 24 * 3600
_LOCAL = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d{1,5})?$")


def enabled() -> bool:
    return os.environ.get("APPROVAL_EMAIL_LINKS", "false").strip().lower() in ("1", "true", "yes", "on")


def base_url() -> str:
    """The address the link starts with, or '' when it is missing or unsafe (https, or http only on this computer)."""
    raw = os.environ.get("APPROVAL_LINK_BASE_URL", "").strip().rstrip("/")
    if raw.startswith("https://") and len(raw) > 8 and not re.search(r"[\s<>\"']", raw):
        return raw
    if _LOCAL.match(raw):
        return raw
    if raw:
        logger.warning("APPROVAL_LINK_BASE_URL must be https:// (or http://localhost); no link will be sent")
    return ""


def _key() -> bytes:
    from core.config import get_settings
    return hmac.new(get_settings().CLAUDEOS_SECRET_KEY.encode("utf-8"), b"facykeos approval-link v1", hashlib.sha256).digest()


def _sig(approval_id: str, exp: int, input_hash: str) -> str:
    return hmac.new(_key(), f"{approval_id}|{exp}|{input_hash}".encode("utf-8"), hashlib.sha256).hexdigest()


def make_token(approval_id: str, input_hash: str, expires_at_epoch: int) -> str:
    exp = int(min(expires_at_epoch, time.time() + MAX_LINK_S))
    return f"{approval_id}.{exp}.{_sig(approval_id, exp, input_hash)}"


def make_link(approval_id: str, input_hash: str, expires_at_epoch: int) -> str:
    """The full link, or '' when links are off or the base address is not usable."""
    if not enabled():
        return ""
    base = base_url()
    if not base:
        return ""
    return f"{base}/api/v1/approvals/link/{make_token(approval_id, input_hash, expires_at_epoch)}"


def check_token(token: str) -> tuple[str, dict] | None:
    """Return (approval_id, approval row) when the token is genuine, unexpired and matches the stored input; else None.
    Never says which part failed."""
    try:
        aid, exp_s, sig = (token or "").split(".")
        exp = int(exp_s)
    except ValueError:
        return None
    if not re.fullmatch(r"[0-9a-f-]{36}", aid) or not re.fullmatch(r"[0-9a-f]{64}", sig) or exp < time.time():
        return None
    from core import approvals
    row = approvals.get(aid)
    if not row or not hmac.compare_digest(sig, _sig(aid, exp, row["input_hash"])):
        return None
    return aid, row
