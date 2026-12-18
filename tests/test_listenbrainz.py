"""ListenBrainz taste signal: parsing, paging, the play-count floor, and its empty and error answers."""

from pathlib import Path

import httpx
import pytest

from quartermaster.config import DEFAULTS, Settings
from quartermaster.integrations import listenbrainz as lb


class Resp:
    def __init__(self, status, data=None):
        self.status_code, self.data = status, data

    def json(self):
        if self.data is None:
            raise ValueError("no body")
        return self.data


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(vault=tmp_path, prefs=DEFAULTS, listenbrainz_user="someone")


def artists(*rows):
    return {"payload": {"artists": [{"artist_name": n, "listen_count": p} for n, p in rows]}}


def test_artist_names_drops_barely_played_artists(settings, monkeypatch):
    monkeypatch.setattr(lb.httpx, "get", lambda *a, **k: Resp(200, artists(("aespa", 900), ("Once", 2))))
    assert lb.artist_names(settings) == {"aespa"}


def test_pages_past_a_hundred(settings, monkeypatch):
    calls = []

    def get(url, timeout, params):
        calls.append(params)
        start = params["offset"]
        return Resp(200, artists(*[(f"a{i}", 50) for i in range(start, min(start + params["count"], 150))]))

    monkeypatch.setattr(lb.httpx, "get", get)
    rows = lb.top_artists(settings, "year", 200)
    assert len(rows) == 150 and [c["offset"] for c in calls] == [0, 100]
    assert calls[0]["range"] == "year"


def test_new_account_without_stats_is_empty_not_an_error(settings, monkeypatch):
    monkeypatch.setattr(lb.httpx, "get", lambda *a, **k: Resp(204))
    assert lb.top_artists(settings) == [] and lb.summary(settings) == "No listens in the last year."


def test_unknown_user_and_refusals_are_reported(settings, monkeypatch):
    monkeypatch.setattr(lb.httpx, "get", lambda *a, **k: Resp(404, {"error": "Cannot find user"}))
    with pytest.raises(lb.ListenBrainzError, match="no user 'someone'"):
        lb.top_artists(settings)
    monkeypatch.setattr(lb.httpx, "get", lambda *a, **k: Resp(400, {"error": "Bad range"}))
    with pytest.raises(lb.ListenBrainzError, match="Bad range"):
        lb.top_artists(settings)


def test_network_errors_are_short(settings, monkeypatch):
    def boom(*a, **k):
        raise httpx.ConnectError("failed for https://api.listenbrainz.org/1/stats/user/someone/artists")

    monkeypatch.setattr(lb.httpx, "get", boom)
    with pytest.raises(lb.ListenBrainzError) as info:
        lb.top_artists(settings)
    assert info.value.__cause__ is None


def test_unconfigured_raises(tmp_path):
    with pytest.raises(RuntimeError, match="listenbrainz_user"):
        lb.top_artists(Settings(vault=tmp_path, prefs=DEFAULTS))


def test_top_tracks_text_names_track_artist_and_plays(settings, monkeypatch):
    data = {"payload": {"recordings": [{"track_name": "Supernova", "artist_name": "aespa", "listen_count": 41}]}}
    monkeypatch.setattr(lb.httpx, "get", lambda *a, **k: Resp(200, data))
    assert lb.top_tracks_text(settings, "week", 5) == "- Supernova by aespa (41 plays)"


def test_lastfm_period_names_still_work_and_bad_ones_are_refused(settings, monkeypatch):
    seen = []
    monkeypatch.setattr(lb.httpx, "get", lambda url, timeout, params: seen.append(params["range"]) or Resp(204))
    lb.top_artists(settings, "12month")
    assert seen == ["year"]
    monkeypatch.setattr(lb.httpx, "get", lambda *a, **k: pytest.fail("no request expected"))
    with pytest.raises(lb.ListenBrainzError, match="period must be one of"):
        lb.top_artists_text(settings, "last_week")
