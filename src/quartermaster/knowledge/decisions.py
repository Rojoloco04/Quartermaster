"""The decision log: what the owner decided in conversation, and why.

A choice made in a DM ("keep the digest daily", "not the Chase account yet")
used to live only in that session's transcript, which "start fresh" leaves
behind. The owner agent calls the qm server's ``record_decision`` tool when the
owner settles something, and a dated line lands in ``facts/decisions.md``.

Unlike lessons it isn't put in every prompt (it only grows, and most turns
don't need it): it's a facts file, so the agent finds it the way it finds any
fact (OWNER_LIMITS says to check it before re-raising a settled question), the
owner reads and edits it in ``qm web``, and reconcile reads it beside the rest.
A newer decision that reverses an older one is a new line; the old one stays,
because why it changed is the point of keeping a log.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from ..config import Settings


HEADER = """# Decisions

What was decided and why, recorded when it was decided. A newer line that
reverses an older one doesn't delete it: the history is the point.

"""


def decisions_path(settings: Settings) -> Path:
    return settings.facts_dir / "decisions.md"


def _one_line(text: str) -> str:
    return " ".join(text.split()).rstrip(".")


def add(path: Path, decision: str, why: str, today: date | None = None) -> bool:
    """Append one decision as a dated bullet. False if that decision is
    already the newest line about it (a repeat in the same conversation)."""
    what, reason = _one_line(decision), _one_line(why)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(HEADER, encoding="utf-8")
    existing = path.read_text(encoding="utf-8")
    if f": {what.lower()}. why:" in existing.lower():
        return False
    line = f"- {(today or date.today()).isoformat()}: {what}. Why: {reason}."
    # A blank line between the header's prose and the first bullet.
    gap = "\n\n" if not any(row.startswith("- ") for row in existing.splitlines()) else "\n"
    path.write_text(f"{existing.rstrip()}{gap}{line}\n", encoding="utf-8")
    return True
