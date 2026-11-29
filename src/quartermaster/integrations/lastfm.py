"""Last.fm, as a taste signal.

The whole scrobble history across every player: the digest's answer to "do I
actually like this artist" for on-sales and events, and the owner agent's
view of what's been playing (``qm mcp lastfm``).

Public data, so no OAuth: an API key and a username. The key travels in the
query string, so no error message here ever includes the request URL.
"""

from __future__ import annotations

import httpx

from ..config import Settings

API = "https://ws.audioscrobbler.com/2.0/"
PERIODS = ("overall", "7day", "1month", "3month", "6month", "12month")

# An artist scrobbled a handful of times (a playlist shuffle, one curious
# listen) is not a taste signal worth an on-sale line.
MIN_PLAYS = 5


class LastfmError(RuntimeError):
    pass


def _get(settings: Settings, method: str, period: str, limit: int) -> dict:
    settings.require("lastfm_api_key", "lastfm_user")
    if period not in PERIODS:
        raise LastfmError(f"period must be one of {', '.join(PERIODS)}.")
    try:
        resp = httpx.get(API, timeout=15, params={
            "method": method, "user": settings.lastfm_user,
            "api_key": settings.lastfm_api_key, "period": period,
            "limit": max(1, min(int(limit), 1000)), "format": "json",
        })
        data = resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise LastfmError(f"Last.fm request failed ({type(exc).__name__}).") from None
    if "error" in data:
        raise LastfmError(f"Last.fm refused the request: {data.get('message', data['error'])}")
    return data


def top_artists(settings: Settings, period: str = "12month", limit: int = 100) -> list[tuple[str, int]]:
    """(artist, playcount), most-played first."""
    artists = (_get(settings, "user.gettopartists", period, limit).get("topartists") or {}).get("artist") or []
    return [(a["name"], int(a.get("playcount") or 0)) for a in artists if a.get("name")]


def top_tracks(settings: Settings, period: str = "3month", limit: int = 20) -> list[tuple[str, str, int]]:
    """(track, artist, playcount), most-played first."""
    tracks = (_get(settings, "user.gettoptracks", period, limit).get("toptracks") or {}).get("track") or []
    return [
        (t["name"], (t.get("artist") or {}).get("name", "?"), int(t.get("playcount") or 0))
        for t in tracks if t.get("name")
    ]


def top_artists_text(settings: Settings, period: str = "3month", limit: int = 20) -> str:
    rows = top_artists(settings, period, max(1, min(int(limit), 100)))
    return "\n".join(f"- {name} ({plays} plays)" for name, plays in rows) or f"No scrobbles in {period}."


def top_tracks_text(settings: Settings, period: str = "3month", limit: int = 20) -> str:
    rows = top_tracks(settings, period, max(1, min(int(limit), 100)))
    return "\n".join(f"- {name} by {artist} ({plays} plays)" for name, artist, plays in rows) or f"No scrobbles in {period}."


def artist_names(settings: Settings) -> set[str]:
    """Lowercased names worth matching on: last year's and all-time top artists
    with at least ``MIN_PLAYS`` scrobbles."""
    names: set[str] = set()
    for period in ("12month", "overall"):
        names |= {name.lower() for name, plays in top_artists(settings, period, 200) if plays >= MIN_PLAYS}
    return names


def summary(settings: Settings, limit: int = 30) -> str:
    """Last year's top artists as digest context."""
    rows = top_artists(settings, "12month", limit)
    return "\n".join(f"- {name} ({plays} plays)" for name, plays in rows) or "No scrobbles in the last year."
