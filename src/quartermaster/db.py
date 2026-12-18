"""Machine state.

This database holds only things that are derived or countable: what we've
already shown you, Notion sync bookkeeping, Ticketmaster listings.
``prune`` (run after each digest) keeps it from growing without bound.

The rule, and it is load-bearing: **nothing here is the only copy of anything
you would miss.** Delete state.db and you lose "already showed you this" and
the Notion sync's bookkeeping — annoying, not fatal. Everything irreplaceable is markdown in
the vault's git repo. If you ever find yourself wanting to store something here
that isn't recoverable, it belongs in a file instead.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

SCHEMA_VERSION = 9

SCHEMA = """
-- One row per mirrored Notion page. Lets the daily pull skip unchanged pages
-- and lets the stale scan work without re-reading every file.
CREATE TABLE IF NOT EXISTS notion_pages (
    page_id        TEXT PRIMARY KEY,
    vault_path     TEXT NOT NULL,
    title          TEXT,
    last_edited_at TEXT,
    content_hash   TEXT,
    synced_at      TEXT NOT NULL,
    archived       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_notion_pages_edited ON notion_pages(last_edited_at);

-- Stale pages: whether each is new and how often it's been
-- raised. Muting is NOT stored here: mutes are a preference you should be able
-- to read and edit, so they live in System/muted.md.
CREATE TABLE IF NOT EXISTS surfaced (
    item_id     TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,    -- 'stale'
    summary     TEXT,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    times_shown INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_surfaced_kind ON surfaced(kind);

-- One row per Ticketmaster listing, with the same fields the digest's JSON
-- uses for it (digest.Listing), plus when it was shown as an event and as an
-- on-sale. A digest item is a group of these (one show sold as day passes and
-- a bundle), so "shown" is checked across the group.
CREATE TABLE IF NOT EXISTS listings (
    id                TEXT PRIMARY KEY,   -- Ticketmaster's event id
    name              TEXT NOT NULL,
    acts              TEXT NOT NULL,      -- JSON list, headliner first
    local_date        TEXT,               -- YYYY-MM-DD at the venue
    local_time        TEXT,               -- HH:MM, '' when not announced
    venue             TEXT,
    city              TEXT,
    segment           TEXT,               -- Ticketmaster's: Music, Sports, Arts & Theatre...
    genres            TEXT,               -- JSON list: genre, then subgenre ("Hip-Hop/Rap", "Trap")
    distance_miles    REAL,
    url               TEXT,
    onsale_at         TEXT,               -- public on-sale, UTC ISO
    presales          TEXT NOT NULL,      -- JSON list of {name, starts_at}
    first_seen        TEXT NOT NULL,
    considered_at     TEXT,               -- last offered to the model
    considered_taste  TEXT,               -- digest.taste.taste_key at that time
    event_shown_at    TEXT,               -- last shown in the events section
    event_times_shown INTEGER NOT NULL DEFAULT 0,
    onsale_shown_at   TEXT                -- shown in "on sale soon"; never again
);
CREATE INDEX IF NOT EXISTS idx_listings_date ON listings(local_date);

-- Notion edits outside the Claude page, waiting for the owner to press
-- Confirm in Discord. Nothing here is irreplaceable: an unapproved proposal
-- that is lost was never applied, and an applied one is in Notion (with the
-- replaced content backed up into the vault).
CREATE TABLE IF NOT EXISTS pending_writes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id    TEXT NOT NULL,
    page_title TEXT,
    mode       TEXT NOT NULL,    -- 'append' | 'replace' | 'delete' | 'resume' (resume/proposals.py)
    content    TEXT NOT NULL,
    why        TEXT,
    source     TEXT,             -- 'agent' | 'tidy'
    status     TEXT NOT NULL,    -- 'pending' | 'applied' | 'declined' | 'failed'
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_pending_status ON pending_writes(status, id);

-- Timed voice mutes/deafens waiting to be undone (discord_bot/voice_undo.py).
-- Discord's voice mute is a toggle, so the bot undoes it itself; kept here so
-- a restart, or the person leaving voice first, doesn't leave them muted.
CREATE TABLE IF NOT EXISTS voice_undos (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    field    TEXT NOT NULL,    -- 'mute' | 'deafen'
    due_at   TEXT NOT NULL,    -- UTC ISO
    reason   TEXT,
    PRIMARY KEY (guild_id, user_id, field)
);

-- The owner's Crow's Nest DMs, by what each is about (discord_bot/crowsnest.py),
-- so a decided match can be edited or deleted and a finished fill's previews
-- and questions cleared. Lose it and old messages just stay as they are.
CREATE TABLE IF NOT EXISTS crowsnest_messages (
    message_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    key        TEXT NOT NULL,    -- 'job:<uid>' (a match) | 'app:<id>' (a fill's DMs) | 'batch:<notice id>' (a scan's header)
    batch      TEXT,             -- a match's 'batch:<notice id>'
    done       INTEGER NOT NULL DEFAULT 0,   -- a match decided (applied); skipped ones are deleted
    sent_at    TEXT NOT NULL,
    -- A grouped match message (several jobs at one company) is re-rendered
    -- from these: item = the job's uid for all its rows, job = its render
    -- data (JSON, on the item's own row), pos = its place, status = the line
    -- under it once decided.
    item       TEXT,
    job        TEXT,
    pos        INTEGER,
    status     TEXT,
    fav        TEXT,             -- starred: the owner's reason ('' for none); NULL if not starred
    PRIMARY KEY (message_id, key)
);
CREATE INDEX IF NOT EXISTS idx_crowsnest_messages_key ON crowsnest_messages(key);
CREATE INDEX IF NOT EXISTS idx_crowsnest_messages_batch ON crowsnest_messages(batch);
"""


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# How long a connection waits for another's write to finish. The digest
# commits its observations before its slow parts, so a wait is short.
BUSY_TIMEOUT_SECONDS = 30


def connect(db_path: Path) -> sqlite3.Connection:
    """Open the database, creating or migrating its schema if it's behind.

    An up-to-date database is opened without writing: the bot opens it every
    20s, and when every open also wrote ``user_version`` it needed the write
    lock, so it failed with "database is locked" for as long as a digest held
    one (2026-10-03)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=BUSY_TIMEOUT_SECONDS)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version < SCHEMA_VERSION:
        # WAL (kept in the file once set) lets the bot read while a job writes.
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        if version < 3:
            _migrate_to_listings(conn)
        _add_missing_columns(conn)
        if version < 5:
            # v5 removed the wishlist price checks.
            conn.execute("DROP TABLE IF EXISTS price_history")
            conn.execute("DELETE FROM surfaced WHERE kind = 'price'")
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.commit()
    return conn


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    """v4 added ``segment``, ``genres`` and ``considered_taste`` to listings;
    ``CREATE TABLE IF NOT EXISTS`` doesn't touch a table that exists."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(listings)")}
    for column in ("segment", "genres", "considered_taste"):
        if column not in have:
            conn.execute(f"ALTER TABLE listings ADD COLUMN {column} TEXT")
    # v8: grouped Crow's Nest match messages.
    have = {r[1] for r in conn.execute("PRAGMA table_info(crowsnest_messages)")}
    for column, kind in (("item", "TEXT"), ("job", "TEXT"), ("pos", "INTEGER"), ("status", "TEXT"),
                         ("fav", "TEXT")):   # v9: the star
        if column not in have:
            conn.execute(f"ALTER TABLE crowsnest_messages ADD COLUMN {column} {kind}")


def _migrate_to_listings(conn: sqlite3.Connection) -> None:
    """v2 kept Ticketmaster events in ``events_seen`` and their showings in
    ``surfaced``. Carried into ``listings`` so nothing already sent is sent
    again: every event the old digest was handed counts as considered. Not as
    shown: v2 counted every event it handed the model as surfaced, mentioned
    or not, so carrying that over made each one a week-of reminder."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "events_seen" in tables:
        conn.execute(
            """INSERT OR IGNORE INTO listings (id, name, acts, local_date, venue, presales, first_seen, considered_at)
               SELECT event_id, COALESCE(name, ''), '[]', substr(starts_at, 1, 10), venue, '[]', first_seen, first_seen
               FROM events_seen"""
        )
        conn.execute("DROP TABLE events_seen")
    for row in conn.execute("SELECT * FROM surfaced WHERE kind IN ('event', 'presale')").fetchall():
        tm_id = row["item_id"].rsplit("/", 1)[-1]
        conn.execute(
            """INSERT OR IGNORE INTO listings (id, name, acts, presales, first_seen, considered_at)
               VALUES (?, ?, '[]', '[]', ?, ?)""",
            (tm_id, row["summary"] or "", row["first_seen"], row["first_seen"]),
        )
        if row["kind"] == "presale":
            conn.execute("UPDATE listings SET onsale_shown_at = ? WHERE id = ?", (row["last_seen"], tm_id))
    conn.execute("DELETE FROM surfaced WHERE kind IN ('event', 'presale')")


@contextmanager
def session(db_path: Path) -> Iterator[sqlite3.Connection]:
    conn = connect(db_path)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def record_surfaced(conn: sqlite3.Connection, item_id: str, kind: str, summary: str) -> int:
    """Note that an item was shown. Returns how many times it has now been shown.

    Callers use the count to vary tone — first mention reads differently from
    the fourth. Suppression is a separate concern handled by the mute list.
    """
    now = utcnow()
    conn.execute(
        """
        INSERT INTO surfaced (item_id, kind, summary, first_seen, last_seen, times_shown)
        VALUES (?, ?, ?, ?, ?, 1)
        ON CONFLICT(item_id) DO UPDATE SET
            last_seen   = excluded.last_seen,
            times_shown = surfaced.times_shown + 1,
            summary     = excluded.summary
        """,
        (item_id, kind, summary, now, now),
    )
    row = conn.execute("SELECT times_shown FROM surfaced WHERE item_id = ?", (item_id,)).fetchone()
    return int(row["times_shown"])


LISTING_FIELDS = ("name", "acts", "local_date", "local_time", "venue", "city", "segment", "genres",
                  "distance_miles", "url", "onsale_at", "presales")
_JSON_FIELDS = ("acts", "genres", "presales")


def upsert_listing(conn: sqlite3.Connection, listing: dict) -> None:
    """Store what Ticketmaster says now. ``first_seen`` and the shown/considered
    columns are ours and survive; everything else is refreshed. ``acts``,
    ``genres`` and ``presales`` are stored as JSON."""
    values = [json.dumps(listing.get(f) or []) if f in _JSON_FIELDS else listing.get(f)
              for f in LISTING_FIELDS]
    columns = ", ".join(LISTING_FIELDS)
    # A listing found by the on-sale query carries no distance band; keep the one we had.
    updates = ", ".join(
        f"{f} = COALESCE(excluded.{f}, listings.{f})" if f == "distance_miles" else f"{f} = excluded.{f}"
        for f in LISTING_FIELDS
    )
    conn.execute(
        f"INSERT INTO listings (id, {columns}, first_seen) VALUES (?, {', '.join('?' * len(LISTING_FIELDS))}, ?) "
        f"ON CONFLICT(id) DO UPDATE SET {updates}",
        (listing["id"], *values, utcnow()),
    )


def listings_by_id(conn: sqlite3.Connection, ids: list[str]) -> dict[str, sqlite3.Row]:
    if not ids:
        return {}
    rows = conn.execute(f"SELECT * FROM listings WHERE id IN ({', '.join('?' * len(ids))})", ids).fetchall()
    return {row["id"]: row for row in rows}


def mark_listings(conn: sqlite3.Connection, ids: list[str], what: str, taste: str = "") -> None:
    """``considered`` (offered to the model, judging by ``taste``), ``event``
    (shown in the events section) or ``onsale`` (shown in on-sale soon)."""
    if not ids:
        return
    sets = {
        "considered": "considered_at = :now, considered_taste = :taste",
        "event": "event_shown_at = :now, event_times_shown = event_times_shown + 1",
        "onsale": "onsale_shown_at = :now",
    }[what]
    marks = ", ".join(f":id{i}" for i in range(len(ids)))
    conn.execute(f"UPDATE listings SET {sets} WHERE id IN ({marks})",
                 {"now": utcnow(), "taste": taste, **{f"id{i}": v for i, v in enumerate(ids)}})


def reset_digest_marks(conn: sqlite3.Connection) -> dict[str, int]:
    """Forget what the digest has offered and shown, so the next run is like
    the first: every listing's considered/shown marks and every surfaced row
    (stale pages). Observations stay (listings),
    and mutes live in the vault, untouched. For testing; it also means the
    next real digest repeats what earlier ones sent."""
    listings = conn.execute(
        """UPDATE listings SET considered_at = NULL, considered_taste = NULL, event_shown_at = NULL,
               event_times_shown = 0, onsale_shown_at = NULL
           WHERE considered_at IS NOT NULL OR event_shown_at IS NOT NULL OR onsale_shown_at IS NOT NULL"""
    ).rowcount
    surfaced = conn.execute("DELETE FROM surfaced").rowcount
    return {"listings": listings, "surfaced": surfaced}


# How long rows are kept. Nothing here is precious (see the module docstring);
# this only stops the file growing forever.
LISTING_DAYS_AFTER = 30      # after the show's date
DECIDED_WRITES_DAYS = 90
SURFACED_DAYS = 180          # since last raised; one raised again just counts afresh
CROWSNEST_MESSAGE_DAYS = 60  # a match still undecided after this is left as it is


def prune(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, int]:
    """Delete what has outlived its use. Returns rows removed per table."""
    now = now or datetime.now(timezone.utc)

    def ago(days: int) -> str:
        return (now - timedelta(days=days)).isoformat(timespec="seconds")

    removed = {
        "listings": conn.execute(
            "DELETE FROM listings WHERE local_date < ? OR (local_date IS NULL AND first_seen < ?)",
            ((now - timedelta(days=LISTING_DAYS_AFTER)).date().isoformat(), ago(90)),
        ).rowcount,
        "pending_writes": conn.execute(
            "DELETE FROM pending_writes WHERE status != 'pending' AND decided_at < ?",
            (ago(DECIDED_WRITES_DAYS),)).rowcount,
        "surfaced": conn.execute("DELETE FROM surfaced WHERE last_seen < ?", (ago(SURFACED_DAYS),)).rowcount,
        "crowsnest_messages": conn.execute("DELETE FROM crowsnest_messages WHERE sent_at < ?",
                                           (ago(CROWSNEST_MESSAGE_DAYS),)).rowcount,
    }
    return {table: n for table, n in removed.items() if n}


def shown_count(conn: sqlite3.Connection, item_id: str) -> int:
    """How many times an item has been shown, without recording a new one.

    Used by a dry run: it needs the same "mentioned before" context a real
    run would use for tone, but must not itself count as a showing.
    """
    row = conn.execute("SELECT times_shown FROM surfaced WHERE item_id = ?", (item_id,)).fetchone()
    return int(row["times_shown"]) if row else 0


def last_surfaced(conn: sqlite3.Connection, item_id: str) -> str | None:
    row = conn.execute("SELECT last_seen FROM surfaced WHERE item_id = ?", (item_id,)).fetchone()
    return row["last_seen"] if row else None

