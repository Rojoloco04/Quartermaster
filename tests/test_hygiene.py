"""Notion hygiene: findings are facts about the mirror, so the tests are about
not crying wolf (same title in different places, a loose page still in use,
a bookmark anchor, a site that refuses scripts) as much as about finding."""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from quartermaster.config import DEFAULTS, Settings
from quartermaster.digest.render import render
from quartermaster.knowledge import hygiene

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)
OLD, RECENT = "2026-01-01T00:00:00.000Z", "2026-11-20T00:00:00.000Z"
BODY = "A long note about planning a trip to Japan with the itinerary, budget and places to eat. " * 4


def page(root: Path, rel: str, title: str, body: str = "", edited: str = OLD, pid: str | None = None) -> str:
    pid = pid or (rel.replace("/", "").replace("-", "").replace(".md", "") * 8)[:32].ljust(32, "0")
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f'---\nnotion_id: "{pid}"\ntitle: "{title}"\nurl: "https://app.notion.com/p/{pid}"\n'
        f'last_edited: "{edited}"\nnotion_path: "{rel}"\nmirror: true\n---\n\n{body}\n', "utf-8")
    return pid


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    (tmp_path / "notion").mkdir()
    (tmp_path / "notion" / "README.md").write_text("# Notion mirror\n", "utf-8")
    return tmp_path


def settings(vault: Path, claude_page: str = "") -> Settings:
    prefs = {**DEFAULTS, "notion": {**DEFAULTS["notion"], "claude_page_id": claude_page}}
    return Settings(vault=vault, prefs=prefs)


def no_web(url: str):
    raise AssertionError(f"unexpected web check: {url}")


def kinds(found):
    return sorted((f["kind"], f["title"]) for f in found)


def test_same_title_counts_only_in_the_same_place(vault):
    n = vault / "notion"
    page(n, "school/a/notes-11111111.md", "Notes", "[x](./notes/a.md)", pid="1" * 32)
    page(n, "school/b/notes-22222222.md", "Notes", "other", pid="2" * 32)
    page(n, "school/a/notes-33333333.md", "notes!", "third", pid="3" * 32)
    found = hygiene.duplicates(hygiene.load_mirror(n))
    assert len(found) == 1 and "same title" in found[0]["detail"]
    assert found[0]["id"] == f"hygiene:{'1' * 32}/duplicate/{'3' * 32}"


def test_a_copied_page_anywhere_is_a_duplicate(vault):
    n = vault / "notion"
    page(n, "travel/japan-11111111.md", "Japan", BODY, pid="1" * 32)
    page(n, "misc/japan-trip-22222222.md", "Japan trip", BODY + " One more line.", pid="2" * 32)
    page(n, "misc/short-33333333.md", "Short", "tiny", pid="3" * 32)
    found = hygiene.duplicates(hygiene.load_mirror(n))
    assert [f["title"] for f in found] == ["Japan"] and "% the same text" in found[0]["detail"]


def test_orphans_are_loose_forgotten_pages_only(vault):
    n = vault / "notion"
    page(n, "forgotten-11111111.md", "Forgotten", "scrap", pid="1" * 32)
    page(n, "wishlist-22222222.md", "Wishlist", "in use", edited=RECENT, pid="2" * 32)
    page(n, "linked-33333333.md", "Linked", "old", pid="3" * 32)
    page(n, "hub-44444444.md", "Hub", "[Linked](./linked-33333333.md)", pid="4" * 32)
    page(n, "hub/child-55555555.md", "Child", "x", pid="5" * 32)
    page(n, "claude-66666666.md", "Claude", "the agent's", pid="6" * 32)
    found = hygiene.find(settings(vault, claude_page="6" * 32), NOW, check=no_web)
    assert kinds(found) == [("orphan", "Forgotten")], "hub has a child, linked is linked, wishlist is in use, Claude is skipped"


def test_broken_links_flag_only_what_is_provably_broken(vault):
    n = vault / "notion"
    known = page(n, "known-11111111.md", "Known", "x", edited=RECENT, pid="1" * 32)
    body = "\n".join([
        "[Gone](./gone-99999999.md)",
        f"[Here](./known-11111111.md)",
        "[Deleted](https://app.notion.com/p/Deleted-" + "a" * 32 + ")",
        f"[bookmark](https://app.notion.com/p/{known}#" + "b" * 32 + ")",
        "[Dead \\| doc](https://docs.example.com/dead)",
        "[Picky shop](https://shop.example.com/item)",
        "[Fine](https://example.com/ok)",
    ])
    page(n, "hub-22222222.md", "Hub", body, edited=RECENT, pid="2" * 32)
    status = {"https://docs.example.com/dead": 410, "https://shop.example.com/item": 403, "https://example.com/ok": 200}
    found = hygiene.broken_links(hygiene.load_mirror(n), check=status.get)
    details = sorted(f["detail"] for f in found)
    assert details == [
        "link “Dead | doc” is dead (410)",
        "link “Deleted” goes to a Notion page that's deleted or not shared",
        "link “Gone” points at a page that's gone",
    ]
    assert len({f["id"] for f in found}) == 3 and all(f["id"].startswith(f"hygiene:{'2' * 32}/link/") for f in found)


def test_web_checks_are_capped(vault, monkeypatch):
    monkeypatch.setattr(hygiene, "MAX_URL_CHECKS", 2)
    page(vault / "notion", "hub-22222222.md", "Hub", "\n".join(f"[l{i}](https://x.example/{i})" for i in range(5)))
    seen = []
    hygiene.broken_links(hygiene.load_mirror(vault / "notion"), check=lambda u: seen.append(u) or 404)
    assert len(seen) == 2


def test_the_digest_renders_findings_escaped_beside_stale_pages():
    text = render({"date": "2026-11-29", "notion": {
        "stale": [],
        "hygiene": [{"id": "hygiene:x/link/1", "kind": "link", "title": "Fin*ances",
                     "url": "https://n/1", "detail": "link “Budget | Docs_v2” is dead (410)"}],
    }})
    assert "### 🗂️ Notion" in text
    assert "**Fin\\*ances** · link “Budget \\| Docs\\_v2” is dead (410) · [open](<https://n/1>)" in text


def test_an_empty_notion_section_is_left_out():
    assert "Notion" not in render({"date": "2026-11-29", "calendar": {"days": [{"date": "2026-11-29", "events": [
        {"title": "x", "all_day": True}]}]}, "notion": {"stale": [], "hygiene": []}})


def test_digest_shows_each_finding_weekly_skips_muted_and_stale(vault, monkeypatch):
    from datetime import timedelta

    from quartermaster import db, digest
    from quartermaster.knowledge import mutes

    n = vault / "notion"
    page(n, "forgotten-11111111.md", "Forgotten", "scrap", pid="1" * 32)
    page(n, "empty-22222222.md", "Empty", "", pid="2" * 32)
    page(n, "muted-33333333.md", "Muted", "scrap", pid="3" * 32)
    monkeypatch.setattr(hygiene, "check_url", no_web)
    mute_list = [mutes.Mute(item_id="hygiene:" + "3" * 8 + "-" + "3" * 4 + "-" + "3" * 4 + "-" + "3" * 4 + "-" + "3" * 12, note="")]
    s = settings(vault)
    with db.session(vault / "state.db") as conn:
        first = digest._collect_hygiene(s, conn, mute_list, NOW, stale_ids={"2" * 32})
        assert [f["title"] for f in first] == ["Forgotten"], "stale pages aren't orphans too; a dashed mute still mutes"
        db.record_surfaced(conn, first[0]["id"], "hygiene", "Forgotten")
        assert digest._collect_hygiene(s, conn, mute_list, datetime.now(timezone.utc), {"2" * 32}) == [], "shown: not again within a week"
        later = datetime.now(timezone.utc) + timedelta(days=8)
        assert [f["title"] for f in digest._collect_hygiene(s, conn, mute_list, later, {"2" * 32})] == ["Forgotten"]
