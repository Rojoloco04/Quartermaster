"""The dashboard's top: what needs the owner, the next 30 days, the last 30."""

import json
import sqlite3
from datetime import date

from quartermaster.web import overview

TODAY = date(2026, 11, 18)


def test_failed_jobs_skip_ok_running_never_run_and_the_service():
    tasks = [
        {"name": "Quartermaster Digest", "last_run": "11/18/2026 3:15:00 AM", "last_result": "1"},
        {"name": "Quartermaster Sync", "last_run": "11/18/2026 3:00:00 AM", "last_result": "0"},
        {"name": "Quartermaster Backup", "last_run": "never", "last_result": "267011"},
        {"name": "Quartermaster Push", "last_run": "11/18/2026 3:30:00 AM", "last_result": "running"},
        {"name": "Quartermaster Service", "last_run": "11/18/2026 9:00:00 AM", "last_result": "1"},
    ]
    assert overview.failed_jobs(tasks, "Quartermaster Service") == ["digest"]


def test_status_says_all_good_or_lists_what_needs_the_owner_worst_first():
    assert "All good" in overview.status_html([])
    items = overview.needs_you(bot_running=False, failed=["digest"], login_lapsed=True, proposals=1, conflicts=2)
    assert items[0].startswith("Claude's login lapsed")
    html = overview.status_html(items)
    assert "5 things need you" in html
    assert "1 proposed edit waiting" in html and "2 knowledge questions" in html
    assert "One thing needs you" in overview.status_html(["the bot isn't running"])


def test_pending_proposals_and_conflicts_are_counted(tmp_path):
    db = tmp_path / "state.db"
    assert overview.pending_proposals(db) == 0  # no database yet
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE pending_writes (id INTEGER PRIMARY KEY, status TEXT)")
    conn.executemany("INSERT INTO pending_writes (status) VALUES (?)", [("pending",), ("applied",), ("pending",)])
    conn.commit()
    conn.close()
    assert overview.pending_proposals(db) == 2
    conflicts = tmp_path / "conflicts.md"
    conflicts.write_text("# Knowledge conflicts\n\n_Nothing open._\n")
    assert overview.open_conflicts(conflicts) == 0
    conflicts.write_text("# Knowledge conflicts\n\n## Tickets\n- a\n\n## Job\n- b\n")
    assert overview.open_conflicts(conflicts) == 2


DIGEST = {
    "date": "2026-11-17",
    "calendar": {"days": [
        {"date": "2026-11-17", "events": [{"title": "Yesterday", "all_day": False, "start": "09:00", "end": ""}]},
        {"date": "2026-11-18", "events": [{"title": "Push", "all_day": False, "start": "16:00", "end": "17:00"}]},
        {"date": "2026-11-20", "events": [{"title": "Trip", "all_day": True, "start": "", "end": ""}]},
    ]},
    "events": {"items": [
        {"acts": ["John Summit", "Cassian", "Jackie"], "title": "Tour", "first_date": "2026-11-24", "why": "x"},
        {"acts": [], "title": "Far off", "first_date": "2027-03-01"},
    ]},
    "onsales": {"items": [{"acts": ["Tool"], "title": "", "onsale_at": "2026-11-21T15:00:00Z"}]},
}


def test_ahead_keeps_the_next_30_days_by_date_and_kind():
    entries = overview.ahead(DIGEST, TODAY)
    assert [(e["date"].isoformat(), e["kind"], e["label"]) for e in entries] == [
        ("2026-11-18", "plan", "Push 4 pm"),
        ("2026-11-20", "plan", "Trip"),
        ("2026-11-21", "sale", "Tool"),
        ("2026-11-24", "show", "John Summit & Cassian"),
    ]


def test_ahead_html_has_a_cell_per_day_and_says_when_it_is_from_an_older_digest():
    html = overview.ahead_html(overview.ahead(DIGEST, TODAY), TODAY, digest_date="2026-11-17")
    assert html.count("class='day") - html.count("class='day pad'") == 30
    assert html.count("class='day pad'") == TODAY.weekday()  # weeks start on Monday
    assert "on sale: Tool" in html and "show: John Summit" in html
    assert "From the 2026-11-17 digest" in html
    assert "No archived digest" in overview.ahead_html([], TODAY, digest_date="")


def test_newest_digest_skips_unreadable_files(tmp_path):
    (tmp_path / "2026-11-16.json").write_text(json.dumps({"date": "2026-11-16"}))
    (tmp_path / "2026-11-17.json").write_text("{broken")
    (tmp_path / "notes.json").write_text(json.dumps({"date": "nope"}))
    assert overview.newest_digest(tmp_path)["date"] == "2026-11-16"


LOG = """\
2026-11-16 08:00:00,000 INFO quartermaster.agent: [aaaa] turn done: ok=True cost=$0.10 session=s
2026-11-18 08:00:00,000 INFO quartermaster.agent: [bbbb] turn done: ok=True cost=$0.25 session=s
2026-11-18 09:00:00,000 INFO quartermaster.agent: [cccc] turn done: ok=False cost=$0.05 session=s
2026-09-01 09:00:00,000 INFO quartermaster.agent: [dddd] turn done: ok=True cost=$9.00 session=s
"""


def test_daily_turns_counts_the_window_oldest_first():
    days = overview.daily_turns(LOG, TODAY, days=3)
    assert days == [(1, 0.1), (0, 0.0), (2, 0.3)]


def test_sparkline_is_inline_svg_ending_on_the_latest_value():
    svg = overview.sparkline([0, 1, 2], width=100, height=20)
    assert svg.startswith("<svg") and "<polyline" in svg and "cx='100.0'" in svg
    assert overview.sparkline([]) == ""
    assert "<polyline" in overview.sparkline([0, 0])  # all zero doesn't divide by zero


def test_digest_totals_count_picks_reminders_onsales_and_failed_mornings(tmp_path):
    (tmp_path / "2026-11-17.json").write_text(json.dumps(DIGEST))
    (tmp_path / "2026-11-18.json").write_text(json.dumps({
        "events": {"unavailable": "login"}, "onsales": {"items": []},
    }))
    (tmp_path / "2026-09-01.json").write_text(json.dumps(DIGEST))  # outside the window
    totals = overview.digest_totals(tmp_path, TODAY)
    assert totals == {"mornings": 2, "picked": 1, "reminders": 0, "onsales": 1, "failed": 1}


def test_reconcile_edits_are_counted_from_stamped_backup_folders(tmp_path):
    for name in ("2026-11-16_030527", "2026-11-10_030522", "2026-08-01_030500", "junk"):
        (tmp_path / name).mkdir()
    assert overview.reconcile_runs_with_edits(tmp_path, TODAY) == 2
    assert overview.reconcile_runs_with_edits(tmp_path / "missing", TODAY) == 0
