"""ListenBrainz, as a taste signal.

The whole listening history across every player: the digest's answer to "do
I actually like this artist" for on-sales and events, and the owner agent's
view of what's been playing (``qm mcp listenbrainz``).

Replaced Last.fm on 2026-12-17: from 2026-12-01 Last.fm refused every read
call ("Pro Required", error 33) unless the API key's owner pays for Pro.
ListenBrainz's statistics are public: a username, no key, no OAuth. They're
computed by ListenBrainz in batches, so a new account answers 204 (nothing
yet) until its first run.
"""

from __future__ import annotations

import httpx

from ..config import Settings

API = "https://api.listenbrainz.org/1/stats/user/{user}/{entity}"
RANGES = ("week", "month", "quarter", "half_yearly", "year", "all_time",
          "this_week", "this_month", "this_year")
# Last.fm's period names, still accepted (the agent and older prompts use them).
_LASTFM_PERIODS = {"7day": "week", "1month": "month", "3month": "quarter", "6month": "half_yearly",
                   "12month": "year", "overall": "all_time"}
PAGE = 100   # ListenBrainz's most per request

# An artist played a handful of times (a playlist shuffle, one curious
# listen) is not a taste signal worth an on-sale line.
MIN_PLAYS = 5


class ListenBrainzError(RuntimeError):
    pass


def _range(period: str) -> str:
    rng = _LASTFM_PERIODS.get(period, period)
    if rng not in RANGES:
        raise ListenBrainzError(f"period must be one of {', '.join(RANGES)}.")
    return rng


def _get(settings: Settings, entity: str, period: str, limit: int) -> list[dict]:
    """Up to ``limit`` rows of a user statistic, paging ListenBrainz's 100 at a time."""
    settings.require("listenbrainz_user")
    rng, limit = _range(period), max(1, min(int(limit), 1000))
    url = API.format(user=settings.listenbrainz_user, entity=entity)
    rows: list[dict] = []
    while len(rows) < limit:
        try:
            resp = httpx.get(url, timeout=15, params={"range": rng, "count": min(PAGE, limit - len(rows)),
                                                      "offset": len(rows)})
        except httpx.HTTPError as exc:
            raise ListenBrainzError(f"ListenBrainz request failed ({type(exc).__name__}).") from None
        if resp.status_code == 204:          # stats not computed yet (a new account)
            break
        if resp.status_code == 404:
            raise ListenBrainzError(f"ListenBrainz has no user {settings.listenbrainz_user!r}.")
        try:
            data = resp.json()
        except ValueError:
            raise ListenBrainzError(f"ListenBrainz answered {resp.status_code} without JSON.") from None
        if resp.status_code != 200:
            raise ListenBrainzError(f"ListenBrainz refused the request: {data.get('error', resp.status_code)}")
        page = (data.get("payload") or {}).get(entity) or []
        rows += page
        if len(page) < PAGE:
            break
    return rows[:limit]


def top_artists(settings: Settings, period: str = "year", limit: int = 100) -> list[tuple[str, int]]:
    """(artist, listens), most-played first."""
    return [(a["artist_name"], int(a.get("listen_count") or 0))
            for a in _get(settings, "artists", period, limit) if a.get("artist_name")]


def top_tracks(settings: Settings, period: str = "quarter", limit: int = 20) -> list[tuple[str, str, int]]:
    """(track, artist, listens), most-played first."""
    return [(t["track_name"], t.get("artist_name") or "?", int(t.get("listen_count") or 0))
            for t in _get(settings, "recordings", period, limit) if t.get("track_name")]


def top_artists_text(settings: Settings, period: str = "quarter", limit: int = 20) -> str:
    rows = top_artists(settings, period, max(1, min(int(limit), 100)))
    return "\n".join(f"- {name} ({plays} plays)" for name, plays in rows) or f"No listens in {period}."


def top_tracks_text(settings: Settings, period: str = "quarter", limit: int = 20) -> str:
    rows = top_tracks(settings, period, max(1, min(int(limit), 100)))
    return "\n".join(f"- {name} by {artist} ({plays} plays)" for name, artist, plays in rows) or f"No listens in {period}."


def artist_names(settings: Settings) -> set[str]:
    """Lowercased names worth matching on: last year's and all-time top artists
    with at least ``MIN_PLAYS`` listens."""
    names: set[str] = set()
    for period in ("year", "all_time"):
        names |= {name.lower() for name, plays in top_artists(settings, period, 200) if plays >= MIN_PLAYS}
    return names


def summary(settings: Settings, limit: int = 30) -> str:
    """Last year's top artists as digest context."""
    rows = top_artists(settings, "year", limit)
    return "\n".join(f"- {name} ({plays} plays)" for name, plays in rows) or "No listens in the last year."
