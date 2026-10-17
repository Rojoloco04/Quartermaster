"""A lapsed Claude login is noticed, explained and told once.

From 2026-10-15 the CLI's login had lapsed: reconcile failed and the digest
went out without event picks for three nights while ``qm doctor`` said all
good. The conftest points ``auth.marker_path`` at a temp file.
"""

from dataclasses import replace
from pathlib import Path

import pytest
from claude_agent_sdk import ResultMessage

from quartermaster import agent
from quartermaster.agent import auth, parser_profile
from quartermaster.config import Settings

EXPIRED = ("Claude Code returned an error result: Failed to authenticate: "
           "OAuth session expired and could not be refreshed (exit code: 1)")


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(vault=tmp_path / "Vault", claude_cli=None, notion_token="x",
                    discord_bot_token="x", discord_owner_id=123, prefs={})


def _failing(message):
    async def query(*, prompt, options):
        raise RuntimeError(message)
        yield  # pragma: no cover - makes this an async generator

    return query


async def _works(*, prompt, options):
    yield ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False,
                        num_turns=1, session_id="s")


def test_recognises_the_cli_wording():
    assert auth.is_auth_error(EXPIRED)
    assert auth.is_auth_error("Login expired · Please run /login")
    assert not auth.is_auth_error("Overloaded (529)")


async def test_a_night_job_failing_on_login_is_recorded_untold(settings, monkeypatch):
    monkeypatch.setattr(agent.turn, "query", _failing(EXPIRED))
    reply = await agent.ask("pick events", replace(parser_profile(settings, {}), name="digest"))
    assert reply.error == auth.FIX
    state = auth.lapsed()
    assert state and state["told"] is False and "OAuth session expired" in state["error"]


async def test_the_owners_own_turn_counts_as_told(settings, monkeypatch):
    monkeypatch.setattr(agent.turn, "query", _failing(EXPIRED))
    await agent.ask("hi", replace(parser_profile(settings, {}), name="owner"))
    assert auth.lapsed()["told"] is True


async def test_told_stays_told_until_the_login_works(settings, monkeypatch):
    monkeypatch.setattr(agent.turn, "query", _failing(EXPIRED))
    auth.record(EXPIRED, told=False)
    auth.mark_told()
    await agent.ask("pick events", replace(parser_profile(settings, {}), name="digest"))
    assert auth.lapsed()["told"] is True

    monkeypatch.setattr(agent.turn, "query", _works)
    assert (await agent.ask("hi", parser_profile(settings, {}))).ok
    assert auth.lapsed() is None


async def test_other_failures_are_not_a_lapsed_login(settings, monkeypatch):
    monkeypatch.setattr(agent.turn, "query", _failing("Overloaded"))
    reply = await agent.ask("hi", parser_profile(settings, {}))
    assert reply.error == "RuntimeError: Overloaded"
    assert auth.lapsed() is None


def test_describe_names_the_long_lived_token_when_set(monkeypatch):
    monkeypatch.setenv(auth.TOKEN_VAR, "sk-ant-oat-x")
    assert "long-lived" in auth.describe()
    monkeypatch.delenv(auth.TOKEN_VAR)
    assert "/login" in auth.describe()
