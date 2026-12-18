"""ListenBrainz listening history as MCP tools (public statistics: a username, no key)."""

from __future__ import annotations

from mcp.server import MCPServer

from ..integrations import listenbrainz
from . import run


server = MCPServer("listenbrainz")


@server.tool()
def top_artists(period: str = "quarter", limit: int = 20) -> str:
    """The owner's most-played artists with play counts. period is one of
    week, month, quarter, half_yearly, year or all_time (this_week,
    this_month, this_year too): use a long one for "what kind of music do I
    like", week for "what have I been playing"."""
    return run("listenbrainz", listenbrainz.top_artists_text, period, limit)


@server.tool()
def top_tracks(period: str = "quarter", limit: int = 20) -> str:
    """The owner's most-played tracks with play counts. Same periods as top_artists."""
    return run("listenbrainz", listenbrainz.top_tracks_text, period, limit)
