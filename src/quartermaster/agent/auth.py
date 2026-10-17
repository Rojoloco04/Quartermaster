"""A lapsed Claude login, noticed and said once.

The CLI's subscription login lasts about a month. When it lapsed on
2026-10-15, reconcile failed and the digest went out without event picks for
three nights, and ``qm doctor`` still said all good: nothing told the owner.
Now a turn that fails on authentication writes ``claude-auth.json`` beside the
log, the next successful turn removes it, ``qm doctor`` reports it, and the
bot DMs the fix once per lapse (by day).

The lasting fix is ``CLAUDE_CODE_OAUTH_TOKEN`` in ``.env``: a one-year token
from ``claude setup-token``, which the CLI prefers over the ``/login`` one.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

TOKEN_VAR = "CLAUDE_CODE_OAUTH_TOKEN"

# How the CLI words it ("Failed to authenticate: OAuth session expired and
# could not be refreshed", "Login expired · Please run /login", ...).
_SIGNS = (
    "failed to authenticate",
    "oauth session expired",
    "login expired",
    "please run /login",
    "invalid api key",
    "authentication_error",
    "oauth token has expired",
)

FIX = (
    "Claude's login has expired, so every model call fails: DMs, the digest's event picks, "
    "reconcile. To fix it for now, run `claude` in a terminal and `/login`. To stop it recurring "
    f"monthly, run `claude setup-token` and put the token in Quartermaster's `.env` as `{TOKEN_VAR}=...` "
    "(it lasts a year), then restart."
)


def is_auth_error(text: str) -> bool:
    lowered = (text or "").lower()
    return any(sign in lowered for sign in _SIGNS)


def marker_path() -> Path:
    """Beside the log (``Settings.log_path``), so every process finds it
    without a ``Settings``."""
    from platformdirs import user_log_path

    return user_log_path("quartermaster", appauthor=False) / "claude-auth.json"


def lapsed() -> dict | None:
    """The recorded failure (``at``, ``error``, ``told``), or None."""
    try:
        return json.loads(marker_path().read_text("utf-8"))
    except (OSError, ValueError):
        return None


def record(error: str, told: bool) -> None:
    """Note a failed login. ``told``: the failure already reached the owner
    (their own DM or web chat turn), so the bot needn't DM it again. Once told
    stays told until the login works again."""
    told = told or bool((lapsed() or {}).get("told"))
    path = marker_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({
            "at": datetime.now().isoformat(timespec="seconds"), "error": error[:300], "told": told,
        }), "utf-8")
    except OSError:
        log.exception("could not record the login failure at %s", path)


def mark_told() -> None:
    state = lapsed()
    if state and not state.get("told"):
        record(state.get("error", ""), told=True)


def clear() -> None:
    """A turn worked: the login is fine again."""
    path = marker_path()
    if path.exists():
        try:
            path.unlink()
            log.info("Claude login works again; cleared %s", path.name)
        except OSError:
            log.exception("could not clear %s", path)


def describe() -> str:
    """Which credential the CLI will use, for ``qm doctor``."""
    if os.environ.get(TOKEN_VAR):
        return f"long-lived token ({TOKEN_VAR}, from claude setup-token)"
    return "the /login session (lapses about monthly; see claude setup-token)"
