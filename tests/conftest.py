"""Shared test setup."""

import pytest

from quartermaster import cli


@pytest.fixture(autouse=True)
def no_real_log(monkeypatch):
    """``cli.main`` points the root logger at the real quartermaster.log (with
    ``force=True``), and a test that calls it left every later test logging
    there: fake failures and pids showed up in the live log and dashboard."""
    monkeypatch.setattr(cli, "_configure_logging", lambda settings: None)


@pytest.fixture(autouse=True)
def no_real_auth_marker(monkeypatch, tmp_path):
    """Every turn writes or clears the login-lapse marker beside the real log;
    a test's fake failure must not make the live bot DM the owner."""
    from quartermaster.agent import auth

    monkeypatch.setattr(auth, "marker_path", lambda: tmp_path / "claude-auth.json")
