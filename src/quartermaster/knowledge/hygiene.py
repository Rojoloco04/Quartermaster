"""Notion hygiene beyond staleness: duplicates, orphans and broken links.

Read from the vault's Notion mirror, in code, no model: each finding is a
plain fact about the files ("these two pages share a title", "this link
404s"), so there's nothing to judge. The digest shows each one at most weekly
(like a stale page) until it's fixed in Notion or muted; ids nest under the
page, so ``hygiene:<page id>`` mutes everything about one page.

- **Duplicate**: two pages in the same place with the same title (case,
  spacing and punctuation ignored), or any two whose text is at least
  ``SIMILAR`` alike. Same title in different places is normal ("Notes" under
  two subjects).
- **Orphan**: a page at the top of the workspace with no sub-pages, that no
  other page links to, untouched for ``notion.stale_after_days``: something
  created loose and forgotten. A loose page still in use isn't one (the
  owner keeps a to-do and a wishlist at the top on purpose), nor is the
  agent's own Claude page.
- **Broken link**: a link to another mirrored page whose file isn't there, a
  Notion page link (not a bookmark anchor: Notion's markdown endpoint drops
  bookmark URLs, a known gap) to a page the mirror can't see (deleted, or not
  shared with the integration), or a web link that answers 404/410. Other
  failures (timeouts, 403s from sites that refuse scripts) prove nothing and
  are ignored.

Inconsistent tags would be a fourth check, but the mirror holds no database
properties: the workspace has almost no database pages. Add it if that changes.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from itertools import combinations
from pathlib import Path

import httpx

from ..config import Settings
from .notion_clean import notion_id_from_url


log = logging.getLogger(__name__)

SIMILAR = 0.9            # SequenceMatcher ratio that counts as a duplicate
MIN_COMPARE_CHARS = 200  # shorter bodies are stubs: stale's business, not this
MAX_URL_CHECKS = 40      # web links checked per run
URL_TIMEOUT = 8.0
DEAD = {404, 410}

_FIELD = re.compile(r'^(\w+):\s*"?(.*?)"?\s*$')
_LINK = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)\s]+)\)")
_ID_SUFFIX = re.compile(r"-[0-9a-f]{8}$")
_NOTION_HOSTS = ("app.notion.com", "www.notion.so", "notion.so")


@dataclass(frozen=True)
class Page:
    id: str        # bare 32-hex
    title: str
    url: str
    path: Path
    body: str
    edited: str = ""  # ISO, from the frontmatter's last_edited


def _bare(page_id: str) -> str:
    return page_id.replace("-", "").lower()


def load_mirror(notion_dir: Path) -> list[Page]:
    """Every mirrored page (frontmatter + body); the mirror's README is skipped."""
    pages = []
    for path in sorted(notion_dir.rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---\n"):
            continue
        end = text.find("\n---", 4)
        if end == -1:
            continue
        fields = {m[1]: m[2] for line in text[4:end].splitlines() if (m := _FIELD.match(line))}
        if not fields.get("notion_id"):
            continue
        pages.append(Page(
            id=_bare(fields["notion_id"]), title=fields.get("title", "") or "Untitled",
            url=fields.get("url", ""), path=path, body=text[end + 4:].strip(),
            edited=fields.get("last_edited", ""),
        ))
    return pages


def finding_id(page: Page, kind: str, key: str = "") -> str:
    return f"hygiene:{page.id}/{kind}" + (f"/{key}" if key else "")


def _finding(page: Page, kind: str, detail: str, key: str = "") -> dict:
    return {"id": finding_id(page, kind, key), "kind": kind, "title": page.title, "url": page.url, "detail": detail}


def _norm_title(title: str) -> str:
    return re.sub(r"[\W_]+", " ", title.lower()).strip()


def _prose(body: str) -> str:
    """The body without links' targets, so two pages differing only in
    where their child links point aren't told apart by that."""
    return " ".join(_LINK.sub(r"\1", body).split())


def duplicates(pages: list[Page]) -> list[dict]:
    found = []
    for a, b in combinations(pages, 2):
        ta, tb = _norm_title(a.title), _norm_title(b.title)
        if ta and ta == tb and ta != "untitled" and a.path.parent == b.path.parent:
            why = "same title"
        else:
            pa, pb = _prose(a.body), _prose(b.body)
            if min(len(pa), len(pb)) < MIN_COMPARE_CHARS:
                continue
            matcher = SequenceMatcher(None, pa, pb, autojunk=False)
            if matcher.real_quick_ratio() < SIMILAR or matcher.quick_ratio() < SIMILAR:
                continue
            ratio = matcher.ratio()
            if ratio < SIMILAR:
                continue
            why = f"{round(ratio * 100)}% the same text"
        first, second = sorted((a, b), key=lambda p: p.id)
        found.append(_finding(first, "duplicate", f"duplicate of “{second.title}” ({why})", second.id))
    return found


def _resolve(page: Page, target: str) -> Path | None:
    if target.startswith(("http://", "https://", "mailto:", "#")):
        return None
    return (page.path.parent / target.split("#", 1)[0]).resolve()


def orphans(pages: list[Page], notion_dir: Path, older_than: str, skip: set[str] = frozenset()) -> list[dict]:
    """``older_than``: an ISO time; a page edited since is in use. ``skip``:
    page ids that are never orphans (the Claude page)."""
    root = notion_dir.resolve()
    linked: set[str] = set()
    by_path = {p.path.resolve(): p.id for p in pages}
    for page in pages:
        for _, target in _LINK.findall(page.body):
            local = _resolve(page, target)
            if local is not None and local in by_path:
                linked.add(by_path[local])
            elif "#" not in target and any(h in target for h in _NOTION_HOSTS) and (nid := notion_id_from_url(target)):
                linked.add(nid)
    found = []
    for page in pages:
        if page.path.parent.resolve() != root or page.id in linked or page.id in skip:
            continue
        if not page.edited or page.edited.replace("Z", "+00:00") > older_than:
            continue
        children = page.path.parent / _ID_SUFFIX.sub("", page.path.stem)
        if children.is_dir() and any(children.rglob("*.md")):
            continue
        found.append(_finding(page, "orphan", "at the top of the workspace, no sub-pages, nothing links to it"))
    return found


def check_url(url: str) -> int | None:
    """The status a web link answers with, or None if it couldn't be told."""
    try:
        resp = httpx.head(url, timeout=URL_TIMEOUT, follow_redirects=True)
        if resp.status_code in (405, 501):  # HEAD not allowed: ask properly
            resp = httpx.get(url, timeout=URL_TIMEOUT, follow_redirects=True)
        return resp.status_code
    except httpx.HTTPError:
        return None


def broken_links(pages: list[Page], check: Callable[[str], int | None] = check_url) -> list[dict]:
    known = {p.id for p in pages}
    found, checked = [], 0
    for page in pages:
        for text, target in _LINK.findall(page.body):
            # The mirror's markdown escapes (\|, \_); the digest escapes again.
            label = re.sub(r"\\(.)", r"\1", text.strip()) or target
            key = hashlib.sha256(target.encode("utf-8")).hexdigest()[:10]
            local = _resolve(page, target)
            if local is not None:
                if local.suffix == ".md" and not local.exists():
                    found.append(_finding(page, "link", f"link “{label}” points at a page that's gone", key))
                continue
            if not target.startswith(("http://", "https://")):
                continue
            if any(h in target for h in _NOTION_HOSTS):
                nid = notion_id_from_url(target)
                if "#" not in target and nid and nid not in known:
                    found.append(_finding(page, "link", f"link “{label}” goes to a Notion page that's deleted or not shared", key))
                continue
            if checked >= MAX_URL_CHECKS:
                continue
            checked += 1
            status = check(target)
            if status in DEAD:
                found.append(_finding(page, "link", f"link “{label}” is dead ({status})", key))
    return found


def find(settings: Settings, now: datetime | None = None, check: Callable[[str], int | None] = check_url) -> list[dict]:
    """Every finding in the vault's mirror, duplicates first."""
    notion_dir = settings.vault / "notion"
    if not notion_dir.is_dir():
        return []
    now = now or datetime.now(timezone.utc)
    older_than = (now - timedelta(days=settings.prefs["notion"]["stale_after_days"])).isoformat()
    skip = {_bare(settings.prefs["notion"].get("claude_page_id") or "")} - {""}
    pages = load_mirror(notion_dir)
    return duplicates(pages) + orphans(pages, notion_dir, older_than, skip) + broken_links(pages, check)
