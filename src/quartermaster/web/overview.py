"""The top of the dashboard: one sentence saying whether anything needs the
owner, the next 30 days as one strip, and the last 30 days in numbers.

Everything is read from what already exists: the bot's heartbeat, Task
Scheduler, the auth marker, ``state.db``'s pending proposals, the conflicts
file, the newest archived digest's JSON, the log and the vault's git history.
Nothing here asks a model or an API.
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import time
from datetime import date, timedelta
from pathlib import Path

from ..config import Settings
from ..digest.listings import clock
from ..knowledge import reconcile
from .layout import _e

DAYS = 30
_DONE = re.compile(r"^(\d{4}-\d\d-\d\d) .*\[\w+\] turn done: ok=\w+ cost=\$(\S+)")
_STAMP = re.compile(r"^(\d{4}-\d\d-\d\d)_\d{6}$")
_DIGEST = re.compile(r"^\d{4}-\d\d-\d\d$")


# --- Needs you ---------------------------------------------------------------


def failed_jobs(tasks: list[dict], service_name: str) -> list[str]:
    """Scheduled jobs whose last run failed. Never-run and running jobs aren't
    failures; the service task is the bot's, reported with it."""
    out = []
    for t in tasks:
        if t["name"] == service_name or t["last_result"] in ("0", "", "running"):
            continue
        if t["last_run"] in ("never", "N/A", "not scheduled", ""):
            continue
        out.append(t["name"].removeprefix("Quartermaster ").lower())
    return out


def pending_proposals(db_path: Path) -> int:
    """Proposed Notion/resume edits waiting for a Confirm. Read-only: the
    dashboard never migrates or locks ``state.db``."""
    if not db_path.exists():
        return 0
    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=2)
        try:
            return conn.execute("SELECT COUNT(*) FROM pending_writes WHERE status = 'pending'").fetchone()[0]
        finally:
            conn.close()
    except sqlite3.Error:
        return 0


def open_conflicts(path: Path) -> int:
    try:
        text = path.read_text("utf-8")
    except OSError:
        return 0
    return sum(1 for line in text.splitlines() if line.startswith("## "))


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def needs_you(*, bot_running: bool, failed: list[str], login_lapsed: bool,
              proposals: int, conflicts: int) -> list[str]:
    """What the owner should act on, worst first, each a short phrase."""
    items = []
    if login_lapsed:
        items.append("Claude's login lapsed, so every model call fails")
    if not bot_running:
        items.append("the bot isn't running")
    if failed:
        items.append(f"{', '.join(failed)} failed last run")
    if proposals:
        items.append(f"{_plural(proposals, 'proposed edit')} waiting for a Confirm in Discord")
    if conflicts:
        items.append(f"{_plural(conflicts, 'knowledge question')} open")
    return items


def status_html(items: list[str]) -> str:
    if not items:
        return "<p class='status ok'><strong>All good.</strong> <span class='muted'>Bot up, every job's last run ok, nothing waiting on you.</span></p>"
    head = "One thing needs you" if len(items) == 1 else f"{len(items)} things need you"
    first, *rest = items
    body = first[0].upper() + first[1:] + "".join(f"; {i}" for i in rest) + "."
    return f"<p class='status bad'><strong>{head}.</strong> {_e(body)}</p>"


# --- Ahead: the next 30 days ------------------------------------------------------


def newest_digest(folder: Path) -> dict:
    """The newest archived digest's JSON, or {}."""
    files = sorted(p for p in folder.glob("*.json") if _DIGEST.match(p.stem)) if folder.exists() else []
    for path in reversed(files):
        try:
            return json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
    return {}


def _day(value: str) -> date | None:
    try:
        return date.fromisoformat((value or "")[:10])
    except ValueError:
        return None


def _acts(item: dict) -> str:
    return " & ".join(item.get("acts", [])[:2]) or item.get("title") or "?"


def ahead(digest: dict, today: date, days: int = DAYS) -> list[dict]:
    """``[{date, kind, label}]`` within ``days`` of today, by date. Kinds:
    "plan" (calendar), "show" (an event the digest offered), "sale" (an on-sale
    opening). The calendar is as of the digest's build, so only its days from
    today on count."""
    end = today + timedelta(days=days)
    out = []
    for day in (digest.get("calendar") or {}).get("days", []):
        d = _day(day.get("date", ""))
        for ev in day.get("events", []):
            time_ = "" if ev.get("all_day") else clock(ev.get("start", ""))
            out.append({"date": d, "kind": "plan", "label": f"{ev.get('title', '')}{f' {time_}' if time_ else ''}"})
    for item in (digest.get("events") or {}).get("items", []):
        out.append({"date": _day(item.get("first_date", "")), "kind": "show", "label": _acts(item)})
    for item in (digest.get("onsales") or {}).get("items", []):
        out.append({"date": _day(item.get("onsale_at", "")), "kind": "sale", "label": _acts(item)})
    out = [e for e in out if e["date"] and today <= e["date"] < end]
    order = {"plan": 0, "show": 1, "sale": 2}
    return sorted(out, key=lambda e: (e["date"], order[e["kind"]]))


_MARK = {"plan": "", "show": "show: ", "sale": "on sale: "}


def ahead_html(entries: list[dict], today: date, days: int = DAYS, digest_date: str = "") -> str:
    """``days`` cells laid out as calendar weeks (Monday first), each listing
    what's on it. Kinds are told apart by a word and a border, not colour alone."""
    if not digest_date:
        return "<p class='muted'>No archived digest yet: the strip fills from the next one.</p>"
    by_day: dict[date, list[dict]] = {}
    for e in entries:
        by_day.setdefault(e["date"], []).append(e)
    cells = ["<div class='day pad'></div>"] * today.weekday()
    for n in range(days):
        d = today + timedelta(days=n)
        items = "".join(
            f"<li class='k-{e['kind']}' title='{_e(_MARK[e['kind']] + e['label'])}'>{_e(_MARK[e['kind']])}{_e(e['label'])}</li>"
            for e in by_day.get(d, []))
        cls = " we" if d.weekday() >= 5 else ""
        head = "today" if n == 0 else f"{d:%a}"[:2]
        cells.append(f"<div class='day{cls}{' has' if items else ''}'><div class='dh'><b>{d.day}</b> {head}"
                     f"{f' <span class=muted>{d:%b}</span>' if d.day == 1 or n == 0 else ''}</div><ul>{items}</ul></div>")
    note = "" if digest_date == today.isoformat() else (
        f"<p class='muted'>From the {digest_date} digest; today's isn't built yet.</p>")
    return f"<div class='strip'>{''.join(cells)}</div>{note}"


AHEAD_CSS = """
.status { font-size:15px; margin:0 } .status strong { margin-right:4px }
.strip { display:grid; grid-template-columns:repeat(7, minmax(0, 1fr)); gap:4px }
.day { border:1px solid var(--line); border-radius:6px; padding:4px 6px; min-height:56px; font-size:12px; min-width:0 }
.day.pad { border:0 }
@media (max-width: 800px) { .strip { grid-template-columns:1fr } .day:not(.has) { display:none } .day { min-height:0 } }
.day.we { background:var(--code) } .day .dh { color:var(--muted) } .day .dh b { color:var(--fg) }
.day ul { list-style:none; margin:2px 0 0; padding:0 } .day li { overflow:hidden; text-overflow:ellipsis; white-space:nowrap;
  border-left:2px solid var(--line); padding-left:4px; margin-top:2px }
.day li.k-plan { border-left-color:var(--fg) } .day li.k-show { border-left-color:var(--accent) }
.day li.k-sale { border-left-style:dashed; border-left-color:var(--accent) }
.recap { display:grid; grid-template-columns:repeat(auto-fit, minmax(200px, 1fr)); gap:12px 24px }
.recap .n { font-size:22px; font-weight:600; font-variant-numeric:tabular-nums } .recap .l { color:var(--muted); font-size:12px }
.spark { vertical-align:middle; color:var(--accent) }
"""


# --- Recap: the last 30 days ----------------------------------------------------


def daily_turns(log_text: str, today: date, days: int = DAYS) -> list[tuple[int, float]]:
    """(turns, dollars) per day for the ``days`` up to and including today, oldest first."""
    start = today - timedelta(days=days - 1)
    counts = [[0, 0.0] for _ in range(days)]
    for line in log_text.splitlines():
        m = _DONE.match(line)
        if not m:
            continue
        d = _day(m[1])
        if d is None or not start <= d <= today:
            continue
        try:
            cost = float(m[2])
        except ValueError:
            cost = 0.0
        slot = counts[(d - start).days]
        slot[0] += 1
        slot[1] += cost
    return [(n, round(c, 4)) for n, c in counts]


def sparkline(values: list[float], width: int = 120, height: int = 22) -> str:
    """A word-sized line of ``values`` (oldest first) as inline SVG, the
    latest value dotted."""
    if not values:
        return ""
    top = max(values) or 1
    step = width / max(1, len(values) - 1)
    pts = [(round(i * step, 1), round(height - 2 - (v / top) * (height - 4), 1)) for i, v in enumerate(values)]
    line = " ".join(f"{x},{y}" for x, y in pts)
    x, y = pts[-1]
    return (f"<svg class='spark' width='{width}' height='{height}' viewBox='0 0 {width} {height}' aria-hidden='true'>"
            f"<polyline points='{line}' fill='none' stroke='currentColor' stroke-width='1.2'/>"
            f"<circle cx='{x}' cy='{y}' r='2' fill='currentColor'/></svg>")


def digest_totals(folder: Path, today: date, days: int = DAYS) -> dict:
    """Counted from the archived digests' JSON: mornings sent, events picked,
    reminders, on-sales, and mornings a section couldn't be checked."""
    start = today - timedelta(days=days - 1)
    totals = {"mornings": 0, "picked": 0, "reminders": 0, "onsales": 0, "failed": 0}
    for path in folder.glob("*.json") if folder.exists() else []:
        d = _day(path.stem) if _DIGEST.match(path.stem) else None
        if d is None or not start <= d <= today:
            continue
        try:
            digest = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        totals["mornings"] += 1
        items = (digest.get("events") or {}).get("items", [])
        totals["picked"] += sum(1 for i in items if i.get("why"))
        totals["reminders"] += sum(1 for i in items if i.get("reminder"))
        totals["onsales"] += len((digest.get("onsales") or {}).get("items", []))
        if any("unavailable" in (digest.get(s) or {}) for s in ("calendar", "events", "onsales", "notion")):
            totals["failed"] += 1
    return totals


def reconcile_runs_with_edits(backups: Path, today: date, days: int = DAYS) -> int:
    """Nights reconcile changed a facts file (each leaves a stamped backup folder)."""
    start = today - timedelta(days=days - 1)
    if not backups.exists():
        return 0
    return sum(1 for p in backups.iterdir()
               if (m := _STAMP.match(p.name)) and (d := _day(m[1])) and start <= d <= today)


def facts_changed(vault: Path, days: int = DAYS) -> list[str]:
    """``facts/`` files changed in the vault's git history over ``days``."""
    try:
        out = subprocess.run(
            ["git", "-C", str(vault), "log", f"--since={days}.days.ago", "--name-only", "--format=", "--", "facts/"],
            capture_output=True, text=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted({line.strip() for line in out.stdout.splitlines() if line.strip()}) if out.returncode == 0 else []


# The page re-renders every 15s for its live sections; the recap reads the
# whole log and runs git, and its numbers move daily, so it's cached.
RECAP_MAX_AGE = 600
_recap_cache: dict = {"at": 0.0, "key": None, "html": ""}


def _log_text(path: Path, limit: int = 12_000_000) -> str:
    try:
        with path.open("rb") as fh:
            size = path.stat().st_size
            fh.seek(max(0, size - limit))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


def recap_html(settings: Settings, today: date | None = None) -> str:
    today = today or date.today()
    key = (str(settings.vault), today)
    if _recap_cache["key"] == key and time.monotonic() - _recap_cache["at"] < RECAP_MAX_AGE:
        return _recap_cache["html"]
    per_day = daily_turns(_log_text(settings.log_path), today)
    turns, spend = sum(n for n, _ in per_day), sum(c for _, c in per_day)
    digests = digest_totals(settings.digests_dir, today)
    facts = facts_changed(settings.vault)
    edits = reconcile_runs_with_edits(settings.system_dir / "backups" / "reconcile", today)

    def stat(n: object, label: str, extra: str = "") -> str:
        return f"<div><div class='n'>{n} {extra}</div><div class='l'>{label}</div></div>"

    facts_list = ", ".join(Path(f).stem for f in facts[:6]) + (" ..." if len(facts) > 6 else "")
    html = "<div class='recap'>" + "".join([
        stat(turns, f"agent turns, {per_day[-1][0]} today", sparkline([n for n, _ in per_day])),
        stat(f"${spend:.2f}", "model cost as logged",
             sparkline([c for _, c in per_day])),
        stat(digests["picked"], f"events picked for you over {_plural(digests['mornings'], 'digest')}, "
                                f"plus {_plural(digests['reminders'], 'reminder')}"),
        stat(digests["onsales"], "on-sales flagged"),
        stat(len(facts), f"facts files changed{f': {facts_list}' if facts else ''}"),
        stat(edits, "nights reconcile tidied facts"),
    ]) + "</div>"
    if digests["failed"]:
        html += (f"<p class='bad'>{_plural(digests['failed'], 'digest')} had a section it couldn't check: "
                 f"open one under Digests for why.</p>")
    _recap_cache.update(at=time.monotonic(), key=key, html=html)
    return html


def ahead_section(settings: Settings, today: date | None = None) -> str:
    today = today or date.today()
    digest = newest_digest(settings.digests_dir)
    return ahead_html(ahead(digest, today), today, digest_date=digest.get("date", ""))


def status_section(settings: Settings, *, bot_running: bool, tasks: list[dict], service_name: str,
                   login_lapsed: bool) -> str:
    return status_html(needs_you(
        bot_running=bot_running, failed=failed_jobs(tasks, service_name), login_lapsed=login_lapsed,
        proposals=pending_proposals(settings.db_path), conflicts=open_conflicts(reconcile.conflicts_path(settings))))
