"""Task Scheduler wiring: only the pure command-building is tested here -
`install`/`remove`/`status` shell out to schtasks.exe and aren't worth faking."""

from pathlib import Path

import pytest

from quartermaster.config import Settings
from quartermaster.ops import schedule
from quartermaster.ops.schedule import DIGEST_TASK, RETIRED_TASKS, SYNC_TASK, TASKS, build_tasks


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        vault=tmp_path / "Vault",
        claude_cli=None,
        notion_token=None,
        discord_bot_token=None,
        discord_owner_id=None,
        prefs={"digest": {"weekday": "sunday", "hour": 18, "calendar_days_ahead": 7}},
    )


class TestBuildTasks:
    def test_rejects_an_unknown_cadence(self, settings):
        with pytest.raises(ValueError, match="daily.*weekly"):
            build_tasks(settings, "monthly")

    def test_weekly_cadence_builds_on_the_configured_weekday_at_night(self, settings):
        # Built with the chores; the bot delivers it at digest.hour.
        tasks = build_tasks(settings, "weekly")
        digest = next(t for t in tasks if t.name == DIGEST_TASK)
        assert digest.schedule_args == ["/sc", "weekly", "/d", "SUN", "/st", "03:15"]

    def test_daily_cadence_drops_the_weekday(self, settings):
        tasks = build_tasks(settings, "daily")
        digest = next(t for t in tasks if t.name == DIGEST_TASK)
        assert digest.schedule_args == ["/sc", "daily", "/st", "03:15"]
        assert "/d" not in digest.schedule_args

    def test_presales_are_in_the_digest_not_a_task_of_their_own(self, settings):
        tasks = build_tasks(settings, "weekly")
        assert next(t for t in tasks if t.name == DIGEST_TASK).command[-1] == "digest"
        assert not any("presale" in t.command[-1] for t in tasks)
        # The old task is deleted on install, and never listed on the dashboard.
        assert "Quartermaster Presale Check" in RETIRED_TASKS and not set(RETIRED_TASKS) & set(TASKS)

    def test_every_job_runs_windowless(self, settings):
        # qm.exe is a console program: registered as it, each job opened a
        # Windows Terminal at its hour (the 18:00 digest, 2026-09-22).
        for task in build_tasks(settings, "daily"):
            assert task.command[0].endswith("pythonw.exe") and task.command[1:3] == ["-m", "quartermaster.cli"]

    def test_notion_sync_runs_daily_before_the_other_jobs(self, settings):
        # The stale-page scan reads the mirror; it must not be days old.
        sync = next(t for t in build_tasks(settings, "weekly") if t.name == SYNC_TASK)
        assert sync.command[-1] == "sync"
        assert sync.schedule_args == ["/sc", "daily", "/st", "03:00"]

    def test_chores_run_in_order_five_minutes_or_more_apart_within_three_am(self, settings):
        # Model-using jobs spend a 5-hour window that must close before the
        # owner's day; each must finish before the next reads its output.
        times = [schedule.SYNC_TIME, schedule.RECONCILE_TIME, schedule.TIDY_TIME,
                 schedule.DIGEST_TIME, schedule.PUSH_TIME, schedule.BACKUP_TIME]
        minutes = [int(t[:2]) * 60 + int(t[3:]) for t in times]
        assert all(b - a >= 5 for a, b in zip(minutes, minutes[1:]))
        assert minutes[0] == 180 and minutes[-1] < 240


def test_service_task_runs_windowless_forever_and_once():
    import xml.etree.ElementTree as ET

    from quartermaster.ops.schedule import service_xml

    xml = service_xml(r"DESK&TOP\you", r"C:\q\.venv\Scripts\pythonw.exe", r"C:\q")
    ns = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
    root = ET.fromstring(xml.split("?>", 1)[1])  # parses, with the user name escaped
    assert root.find("t:Triggers/t:LogonTrigger/t:UserId", ns).text == r"DESK&TOP\you"
    settings = root.find("t:Settings", ns)
    assert settings.find("t:ExecutionTimeLimit", ns).text == "PT0S"  # the default kills it after 72h
    assert settings.find("t:MultipleInstancesPolicy", ns).text == "IgnoreNew"
    assert settings.find("t:StopIfGoingOnBatteries", ns).text == "false"
    exec_ = root.find("t:Actions/t:Exec", ns)
    assert exec_.find("t:Command", ns).text.endswith("pythonw.exe")
    assert exec_.find("t:Arguments", ns).text == "-m quartermaster.cli serve"


def test_jobmail_runs_at_0320_only_with_crowsnest(settings, monkeypatch):
    from quartermaster.ops import schedule

    monkeypatch.setattr(schedule, "crowsnest_installed", lambda: True)
    task = next(t for t in build_tasks(settings, "daily") if t.name == schedule.JOBMAIL_TASK)
    assert task.command[-1] == "jobmail" and task.schedule_args == ["/sc", "daily", "/st", "03:20"]
    monkeypatch.setattr(schedule, "crowsnest_installed", lambda: False)
    assert not any(t.name == schedule.JOBMAIL_TASK for t in build_tasks(settings, "daily"))
    assert schedule.JOBMAIL_TASK in TASKS          # removed with the rest either way
