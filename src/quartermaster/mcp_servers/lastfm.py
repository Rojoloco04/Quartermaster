"""Last.fm listening history as MCP tools (public data: an API key and a username)."""

from __future__ import annotations

from mcp.server import MCPServer

from ..integrations import lastfm
from . import run


server = MCPServer("lastfm")


@server.tool()
def top_artists(period: str = "3month", limit: int = 20) -> str:
    """The owner's most-played artists with play counts. period is one of
    7day, 1month, 3month, 6month, 12month or overall: use a long one for
    "what kind of music do I like", 7day for "what have I been playing"."""
    return run("lastfm", lastfm.top_artists_text, period, limit)


@server.tool()
def top_tracks(period: str = "3month", limit: int = 20) -> str:
    """The owner's most-played tracks with play counts. Same periods as top_artists."""
    return run("lastfm", lastfm.top_tracks_text, period, limit)
