"""The decision log: a settled question stays settled, with its reason, and
nothing tidies the history away."""

from datetime import date
from pathlib import Path

from quartermaster import agent
from quartermaster.config import DEFAULTS, Settings
from quartermaster.knowledge import decisions, reconcile


def test_add_writes_a_dated_line_with_the_reason(tmp_path: Path):
    path = tmp_path / "facts" / "decisions.md"
    assert decisions.add(path, "Keep the digest   daily.", "prefers a daily read", date(2026, 11, 29))
    text = path.read_text("utf-8")
    assert text.startswith("# Decisions")
    assert "- 2026-11-29: Keep the digest daily. Why: prefers a daily read.\n" in text


def test_a_repeat_is_not_logged_twice_but_a_reversal_is(tmp_path: Path):
    path = tmp_path / "decisions.md"
    assert decisions.add(path, "Keep the digest daily", "x")
    assert not decisions.add(path, "keep the digest daily.", "said again")
    assert decisions.add(path, "Switch the digest to weekly", "too much to read")
    lines = [line for line in path.read_text("utf-8").splitlines() if line.startswith("- ")]
    assert len(lines) == 2, "the older decision stays: the history is the point"


def test_record_decision_tool(tmp_path: Path, monkeypatch):
    from quartermaster import mcp_servers
    from quartermaster.mcp_servers import qm

    monkeypatch.setattr(mcp_servers, "settings", lambda: Settings(vault=tmp_path))
    monkeypatch.setattr(qm, "settings", lambda: Settings(vault=tmp_path))
    assert "Recorded" in qm.record_decision("Drop HSA tracking here", "building it separately")
    assert qm.record_decision("drop HSA tracking here", "again") == "Already recorded."
    assert "building it separately" in (tmp_path / "facts" / "decisions.md").read_text("utf-8")
    assert "record_decision" in agent.OWNER_LIMITS and "facts/decisions.md" in agent.OWNER_LIMITS
    owner = agent.owner_profile(Settings(vault=tmp_path))
    assert agent.check_tool(owner, "mcp__qm__record_decision", {}) is None


def test_reconcile_never_rewrites_the_log(tmp_path: Path):
    (tmp_path / "facts").mkdir()
    path = tmp_path / "facts" / "decisions.md"
    decisions.add(path, "Keep the digest daily", "x")
    decisions.add(path, "Switch the digest to weekly", "y")
    before = path.read_text("utf-8")
    settings = Settings(vault=tmp_path, prefs=DEFAULTS)
    edit = {"file": "facts/decisions.md", "summary": "merged", "content": before.replace("- ", "* ", 1)}
    applied, skipped = reconcile.apply_edits(settings, [edit], {"facts/decisions.md": before})
    assert applied == [] and "never rewritten" in skipped[0]
    assert path.read_text("utf-8") == before
