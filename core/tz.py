"""Which time zone FacykeOS schedules and reports in: the one of the computer it runs on, unless you say otherwise.

  SCHEDULER_TIMEZONE=auto (the default, or empty)  use this computer's own time zone, and notice when it changes (you travel, the clock
                                                   is moved to another country): the scheduler re-checks every few minutes
  SCHEDULER_TIMEZONE=Europe/Berlin (any IANA name) always use exactly that zone
  A workflow may still name its own zone in its schedule (e.g. a client in Tokyo); "auto" or "local" there means "follow this module".

If the zone cannot be detected, or a configured name is not valid, the answer is UTC (never a guessed country) and a warning is logged.
Servers and containers usually run in UTC: set SCHEDULER_TIMEZONE there if the jobs should follow a local clock.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from zoneinfo import ZoneInfo

logger = logging.getLogger("claudeos.tz")

AUTO = ("", "auto", "local", "system")
_TTL_S = 60.0
_lock = threading.Lock()
_cache: dict = {"at": -1e9, "value": None}
_warned: set[str] = set()


def _warn_once(message: str) -> None:
    if message not in _warned:
        _warned.add(message)
        logger.warning(message)


def is_valid(name: str) -> bool:
    try:
        ZoneInfo(name)
        return True
    except Exception:
        return False


def is_auto(name: str | None) -> bool:
    return (name or "").strip().lower() in AUTO


def configured() -> str:
    """What SCHEDULER_TIMEZONE says ('' when unset)."""
    try:
        from core.config import get_settings
        return (get_settings().SCHEDULER_TIMEZONE or "").strip()
    except Exception:
        return (os.environ.get("SCHEDULER_TIMEZONE", "") or "").strip()


def detect() -> str:
    """The IANA name of this computer's time zone, or '' when it cannot be told. Reads the operating system each time."""
    try:
        import tzlocal
        name = str(tzlocal.get_localzone_name() or "")
    except Exception:
        name = ""
    return name if name and is_valid(name) else ""


def describe(refresh: bool = False) -> dict:
    """{'timezone', 'source': 'setting' | 'detected' | 'fallback', 'configured', 'detected'}. Cached for a minute unless refresh."""
    now = time.monotonic()
    with _lock:
        if not refresh and _cache["value"] is not None and now - _cache["at"] < _TTL_S:
            return _cache["value"]
    cfg = configured()
    found = detect()
    if cfg and not is_auto(cfg):
        if is_valid(cfg):
            out = {"timezone": cfg, "source": "setting"}
        else:
            _warn_once(f"SCHEDULER_TIMEZONE '{cfg}' is not a known time zone name; using this computer's zone instead")
            out = {"timezone": found or "UTC", "source": "detected" if found else "fallback"}
    elif found:
        out = {"timezone": found, "source": "detected"}
    else:
        _warn_once("Could not tell this computer's time zone; using UTC. Set SCHEDULER_TIMEZONE (for example Europe/Berlin) to choose one.")
        out = {"timezone": "UTC", "source": "fallback"}
    out = {**out, "configured": cfg, "detected": found}
    with _lock:
        _cache.update(at=now, value=out)
    return out


def effective(refresh: bool = False) -> str:
    """The IANA time zone name to schedule and report in right now."""
    return describe(refresh)["timezone"]


def resolve(name: str | None) -> str:
    """A zone named by a workflow or a person: auto/local/empty follows effective(); a valid name is kept; an invalid one follows effective()."""
    if is_auto(name):
        return effective()
    name = str(name).strip()
    if is_valid(name):
        return name
    _warn_once(f"Time zone '{name}' is not a known name; using {effective()} instead")
    return effective()
