"""Timed voice mutes: the undo must outlive a restart and a person leaving voice.

Discord's voice mute is a toggle, so a forgotten undo leaves someone muted
indefinitely (it sticks across rejoins). These tests are about it never
being forgotten, and never being done twice or after it was overridden.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import discord
import pytest

from quartermaster import db
from quartermaster.discord_bot import voice_undo


class Member:
    def __init__(self, guild, user_id=7, in_voice=True, fail=None):
        self.guild, self.id = guild, user_id
        self.voice = SimpleNamespace(channel="vc") if in_voice else None
        self.edits: list[dict] = []
        self.fail = fail

    async def edit(self, **kwargs):
        if self.fail:
            raise self.fail
        self.edits.append(kwargs)

    def __str__(self):
        return f"member{self.id}"


class Guild:
    def __init__(self, guild_id=1):
        self.id = guild_id
        self.members: dict[int, Member] = {}

    def get_member(self, user_id):
        return self.members.get(user_id)

    async def fetch_member(self, user_id):
        raise discord.NotFound(SimpleNamespace(status=404, reason="x"), "unknown member")


@pytest.fixture
def settings(tmp_path: Path):
    return SimpleNamespace(db_path=tmp_path / "state.db")


def rows(settings):
    with db.session(settings.db_path) as conn:
        return [dict(r) for r in voice_undo.pending(conn)]


def http_error(code: int) -> discord.HTTPException:
    return discord.HTTPException(SimpleNamespace(status=400, reason="Bad Request"), {"code": code, "message": "x"})


async def drain():
    tasks = list(voice_undo._tasks.values())
    if tasks:
        await asyncio.gather(*tasks)


def test_a_timed_mute_is_recorded_then_undone_and_forgotten(settings):
    async def go():
        member = Member(Guild())
        voice_undo.schedule(settings, member, "mute", 0, "asked")
        assert [r["field"] for r in rows(settings)] == ["mute"], "the undo must be on disk before it's due"
        await drain()
        return member

    member = asyncio.run(go())
    assert member.edits == [{"mute": False, "reason": "asked (timed, undone automatically)"}]
    assert rows(settings) == []


def test_after_a_restart_resume_undoes_an_overdue_mute(settings):
    guild = Guild()
    member = Member(guild)
    guild.members[member.id] = member
    with db.session(settings.db_path) as conn:
        voice_undo.add(conn, guild.id, member.id, "deafen", datetime.now(timezone.utc) - timedelta(minutes=5), "r")
    client = SimpleNamespace(get_guild=lambda gid: guild if gid == guild.id else None)

    async def go():
        assert await voice_undo.resume(client, settings) == 1
        await drain()

    asyncio.run(go())
    assert member.edits == [{"deafen": False, "reason": "r (timed, undone automatically)"}]
    assert rows(settings) == []


def test_resume_drops_an_undo_for_a_member_who_is_gone(settings):
    guild = Guild()
    with db.session(settings.db_path) as conn:
        voice_undo.add(conn, guild.id, 99, "mute", datetime.now(timezone.utc), "r")
    client = SimpleNamespace(get_guild=lambda gid: guild)
    assert asyncio.run(voice_undo.resume(client, settings)) == 0
    assert rows(settings) == []


def test_someone_out_of_voice_is_unmuted_when_they_rejoin(settings):
    """Discord can't unmute someone not connected, and the mute sticks across
    rejoins: the row waits for them."""
    guild = Guild()
    member = Member(guild, in_voice=False)

    async def go():
        voice_undo.schedule(settings, member, "mute", 0, "r")
        await drain()
        assert member.edits == [] and len(rows(settings)) == 1, "not in voice: kept, not dropped"
        member.voice = SimpleNamespace(channel="vc")
        await voice_undo.on_join(settings, member)

    asyncio.run(go())
    assert member.edits == [{"mute": False, "reason": "r (timed, undone automatically)"}]
    assert rows(settings) == []


def test_rejoining_before_the_timer_is_due_changes_nothing(settings):
    guild = Guild()
    member = Member(guild)
    with db.session(settings.db_path) as conn:
        voice_undo.add(conn, guild.id, member.id, "mute", datetime.now(timezone.utc) + timedelta(minutes=5), "r")
    asyncio.run(voice_undo.on_join(settings, member))
    assert member.edits == [] and len(rows(settings)) == 1


def test_leaving_voice_in_the_race_window_keeps_the_row(settings):
    member = Member(Guild(), fail=http_error(voice_undo.NOT_CONNECTED))
    with db.session(settings.db_path) as conn:
        voice_undo.add(conn, member.guild.id, member.id, "mute", datetime.now(timezone.utc), "r")
    assert asyncio.run(voice_undo.undo(settings, member, "mute", "r")) is False
    assert len(rows(settings)) == 1


def test_a_refusal_retrying_cannot_fix_drops_the_row(settings):
    member = Member(Guild(), fail=discord.Forbidden(SimpleNamespace(status=403, reason="x"), "missing permissions"))
    with db.session(settings.db_path) as conn:
        voice_undo.add(conn, member.guild.id, member.id, "mute", datetime.now(timezone.utc), "r")
    asyncio.run(voice_undo.undo(settings, member, "mute", "r"))
    assert rows(settings) == []


def test_a_plain_unmute_cancels_the_pending_timer(settings):
    """Someone unmuted by hand and then muted indefinitely must not be
    unmuted by the old timer."""
    async def go():
        member = Member(Guild())
        voice_undo.schedule(settings, member, "mute", 60, "r")
        task = voice_undo._tasks[(1, 7, "mute")]
        voice_undo.cancel(settings, member, "mute")
        await asyncio.sleep(0)
        assert task.cancelled()
        return member

    member = asyncio.run(go())
    assert member.edits == [] and rows(settings) == []


def test_a_second_timed_mute_replaces_the_first(settings):
    async def go():
        member = Member(Guild())
        voice_undo.schedule(settings, member, "mute", 60, "first")
        first = voice_undo._tasks[(1, 7, "mute")]
        voice_undo.schedule(settings, member, "mute", 0, "second")
        await asyncio.sleep(0)
        assert first.cancelled()
        await drain()
        return member

    member = asyncio.run(go())
    assert [e["reason"] for e in member.edits] == ["second (timed, undone automatically)"]
