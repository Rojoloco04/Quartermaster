"""Timed voice mutes and deafens, undone even across a restart.

Discord's voice mute has no duration: it's a toggle, so "mute them for 30s"
is a mute now and an unmute later, and the bot owns the later. Each pending
undo is a row in state.db's ``voice_undos`` (one per guild, member and
field, so a re-mute replaces the timer) and a task that sleeps until it's due.

Two ways it used to leave someone muted, both covered here:

- **A restart** lost the in-memory timer. ``resume`` re-schedules every row
  once the bot is ready; one already overdue runs at once.
- **Leaving voice first.** Discord refuses to edit the voice state of someone
  not connected, and a server mute sticks across rejoins. The row stays, and
  ``on_join`` undoes it the moment they come back.

A row is dropped once the undo lands, or when it can never land (the member
or guild is gone, or the bot lost the permission).
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

import discord

from .. import db
from ..config import Settings


log = logging.getLogger(__name__)

# Discord's "Target user is not connected to voice".
NOT_CONNECTED = 40032

# Running timers by (guild_id, user_id, field). Strong references: asyncio
# keeps only weak ones, so an unreferenced task can be collected before it fires.
_tasks: dict[tuple[int, int, str], asyncio.Task] = {}


# --- state.db ---------------------------------------------------------------

def add(conn: sqlite3.Connection, guild_id: int, user_id: int, field: str, due_at: datetime, reason: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO voice_undos (guild_id, user_id, field, due_at, reason) VALUES (?, ?, ?, ?, ?)",
        (guild_id, user_id, field, due_at.astimezone(timezone.utc).isoformat(timespec="seconds"), reason),
    )


def clear(conn: sqlite3.Connection, guild_id: int, user_id: int, field: str) -> None:
    conn.execute("DELETE FROM voice_undos WHERE guild_id = ? AND user_id = ? AND field = ?", (guild_id, user_id, field))


def pending(conn: sqlite3.Connection, guild_id: int | None = None, user_id: int | None = None) -> list[sqlite3.Row]:
    sql, args = "SELECT * FROM voice_undos", []
    if guild_id is not None:
        sql += " WHERE guild_id = ? AND user_id = ?"
        args = [guild_id, user_id]
    return conn.execute(sql + " ORDER BY due_at", args).fetchall()


def _due_at(row: sqlite3.Row) -> datetime:
    return datetime.fromisoformat(row["due_at"])


# --- scheduling --------------------------------------------------------------

def schedule(settings: Settings, member: Any, field: str, seconds: int, reason: str) -> None:
    """Record the undo, then start its timer."""
    due = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    with db.session(settings.db_path) as conn:
        add(conn, member.guild.id, member.id, field, due, reason)
    _start(settings, member, field, due, reason)


def cancel(settings: Settings, member: Any, field: str) -> None:
    """A plain unmute, or a mute with no duration, ends any pending timer:
    the person asked for that state, so a later undo would contradict it."""
    task = _tasks.pop((member.guild.id, member.id, field), None)
    if task is not None:
        task.cancel()
    with db.session(settings.db_path) as conn:
        clear(conn, member.guild.id, member.id, field)


def _start(settings: Settings, member: Any, field: str, due: datetime, reason: str) -> None:
    key = (member.guild.id, member.id, field)
    old = _tasks.pop(key, None)
    if old is not None:
        old.cancel()
    task = asyncio.create_task(_run(settings, member, field, due, reason))
    _tasks[key] = task
    task.add_done_callback(lambda t: _tasks.pop(key, None) if _tasks.get(key) is t else None)


async def _run(settings: Settings, member: Any, field: str, due: datetime, reason: str) -> None:
    wait = (due - datetime.now(timezone.utc)).total_seconds()
    if wait > 0:
        await asyncio.sleep(wait)
    await undo(settings, member, field, reason)


async def undo(settings: Settings, member: Any, field: str, reason: str) -> bool:
    """Turn the mute/deafen off and drop the row. Returns whether it's done.

    Not in voice: the row stays for ``on_join``. A refusal that retrying can't
    fix (no permission, member gone) drops the row and logs it. Anything else
    keeps it, retried at the next restart or rejoin."""
    key = (member.guild.id, member.id, field)
    if member.voice is None:
        log.info("voice %s undo for %s waits: not in voice, undone when they rejoin", field, member)
        return False
    try:
        await member.edit(**{field: False}, reason=f"{reason} (timed, undone automatically)")
    except (discord.Forbidden, discord.NotFound):
        log.exception("voice %s undo for %s refused; dropping it", field, member)
    except discord.HTTPException as exc:
        if exc.code == NOT_CONNECTED:
            log.info("voice %s undo for %s waits: left voice just now", field, member)
        else:
            log.exception("voice %s undo for %s failed; kept for a retry", field, member)
        return False
    except Exception:  # noqa: BLE001 - a failed undo must not kill the bot
        log.exception("voice %s undo for %s failed; kept for a retry", field, member)
        return False
    with db.session(settings.db_path) as conn:
        clear(conn, *key)
    log.info("voice %s undone on %s", field, member)
    return True


async def _member(guild: Any, user_id: int) -> Any | None:
    member = guild.get_member(user_id)
    if member is not None:
        return member
    try:
        return await guild.fetch_member(user_id)
    except discord.HTTPException:
        return None


async def resume(client: Any, settings: Settings) -> int:
    """Restart the timer of every pending undo (on ready, so after a restart).
    Returns how many were scheduled. Safe to call again on a reconnect: a
    running timer is replaced, not doubled."""
    with db.session(settings.db_path) as conn:
        rows = pending(conn)
    started = 0
    for row in rows:
        guild = client.get_guild(row["guild_id"])
        member = await _member(guild, row["user_id"]) if guild is not None else None
        if member is None:
            log.info("dropping voice %s undo for user %s: guild or member gone", row["field"], row["user_id"])
            with db.session(settings.db_path) as conn:
                clear(conn, row["guild_id"], row["user_id"], row["field"])
            continue
        _start(settings, member, row["field"], _due_at(row), row["reason"] or "")
        started += 1
    if started:
        log.info("resumed %d pending voice undo(s)", started)
    return started


async def on_join(settings: Settings, member: Any) -> None:
    """Someone connected to voice: undo whatever came due while they were out."""
    with db.session(settings.db_path) as conn:
        rows = pending(conn, member.guild.id, member.id)
    now = datetime.now(timezone.utc)
    for row in rows:
        if _due_at(row) <= now:
            await undo(settings, member, row["field"], row["reason"] or "")
