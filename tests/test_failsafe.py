"""The Cito API failsafe, tested against saved real responses (no network)."""

import copy
import io
import json
import urllib.error

import pytest

from conftest import FakeFetcher, load
from hltv_scraper import pipeline
from hltv_scraper.browser import BlockedError
from hltv_scraper.sources import cito
from hltv_scraper.validate import validate_match
from test_pipeline import FakeDb, pages

FIXTURES = "tests/fixtures/cito/"


def payload(name):
    with open(FIXTURES + name + ".json") as f:
        return json.load(f)


class FakeResponse(io.BytesIO):
    def __init__(self, body, remaining=400):
        super().__init__(json.dumps(body).encode())
        self.headers = {"X-RateLimit-Monthly-Remaining": str(remaining), "X-RateLimit-Remaining-Minute": "9"}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass


def fake_api(remaining=400):
    routes = {
        "/cs2/live": "live", "/cs2/matches/upcoming": "upcoming", "/cs2/matches/recent": "results",
        "/cs2/rankings/vrs": "vrs", "/cs2/matches/cs2-match-2398326": "match",
        "/cs2/matches/cs2-match-2398326/player-stats": "stats",
    }
    calls = []

    def opener(request, timeout=None):
        path = request.full_url.split("/api/v1", 1)[1].split("?")[0]
        calls.append(path)
        assert request.headers["X-api-key"] == "test-key"
        if path not in routes:
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, io.BytesIO(b"{}"))
        return FakeResponse(payload(routes[path]), remaining - len(calls))

    client = cito.CitoClient("test-key", opener=opener)
    return client, calls


def test_mapping_uses_hltv_ids_and_passes_validation():
    match = cito.to_match(payload("match")["data"], payload("stats")["data"])
    assert (match.match_id, match.team1.team_id, match.team2.team_id) == (2398326, 13857, 6914)
    assert validate_match(match) == []
    honest = {(s.map, s.side): s for s in match.player_stats if s.player_id == 24045}
    # matches the HLTV scrape of the same player/map for CT and T
    assert (honest["Dust 2", "ct"].k, honest["Dust 2", "ct"].d, honest["Dust 2", "ct"].rating) == (5, 11, 0.64)
    assert (honest["Dust 2", "t"].k, honest["Dust 2", "t"].d, honest["Dust 2", "t"].rating) == (2, 3, 0.81)
    assert honest["Dust 2", "total"].kast == 62.5  # 0-1 converted to percent
    assert honest["All", "total"].k == 27 and 1.2 < honest["All", "total"].rating < 1.35
    assert "Nuke" not in {s.map for s in match.scores}  # unplayed third map


def test_id_that_is_not_an_hltv_id_waits_for_hltv_instead_of_crashing_the_scan():
    # 2026-11-20, match 2400546: "integer out of range" on the players insert ended the scan
    stats = copy.deepcopy(payload("stats")["data"])
    stats[0]["playerId"] = "cs2-player-1763670000123"
    with pytest.raises(cito.CitoError, match="not an HLTV id"):
        cito.to_match(payload("match")["data"], stats)

    class Client:
        has_budget = True

        def match(self, match_id):
            return cito.to_match(payload("match")["data"], stats)

    db = FakeDb()
    assert pipeline.Failsafe(db, Client()).match(2398326) is False
    assert not db.matches


def test_listing_mappers():
    up = cito.to_upcoming(payload("upcoming")["data"][0])
    assert (up.match_id, up.team1, up.format, up.live) == (2398841, "Chinggis Warriors", "bo3", False)
    live = cito.to_upcoming(payload("live")["data"][0])
    assert live.live and live.team1 == "LAG"
    res = cito.to_result(payload("results")["data"][0])
    assert (res.match_id, res.score1, res.score2, res.format) == (2398326, 0, 2, "bo3")
    team = cito.to_ranked_team(payload("vrs")["data"][0])
    assert (team.rank, team.team_id, team.name, team.points) == (1, 7020, "Spirit", 2041)


def test_live_endpoint_not_ready_still_gives_the_schedule():
    # seen live: free plan answers /cs2/live with HTTP 503 until its delayed snapshot exists
    client, calls = fake_api()
    real_opener = client._open

    def opener(request, timeout=None):
        if request.full_url.split("?")[0].endswith("/cs2/live"):
            raise urllib.error.HTTPError(request.full_url, 503, "Unavailable", {}, io.BytesIO(
                b'{"error": {"message": "Your Free plan serves live data on a 60 second delay."}}'))
        return real_opener(request, timeout)

    client._open = opener
    matches = client.upcoming()
    assert matches and not any(m.live for m in matches)


def test_client_tracks_quota_and_keeps_reserve():
    client, calls = fake_api(remaining=30)
    client.reserve = 25
    client.rankings()
    assert client.monthly_remaining == 29
    client.monthly_remaining = 25
    with pytest.raises(cito.QuotaExhausted):
        client.rankings()
    assert len(calls) == 1


class BlockedFetcher:
    def __enter__(self):
        raise BlockedError("every backend blocked")

    def __exit__(self, *exc):
        pass


def test_hltv_blocked_failsafe_fills_in_then_hltv_replaces_it():
    db = FakeDb()
    client, calls = fake_api()
    failsafe = pipeline.Failsafe(db, client)

    report = pipeline.update(db, BlockedFetcher, top=0, retries=0, backoff=0, failsafe=failsafe)
    assert db.upcoming and len(db.rankings) == 3
    assert 2398326 in db.queue
    assert db.sources[2398326] == "cito" and report.failed  # HLTV page failed, backup stored it
    assert set(calls) >= {"/cs2/rankings/vrs", "/cs2/live", "/cs2/matches/recent",
                          "/cs2/matches/cs2-match-2398326/player-stats"}

    # still blocked: listings are paced, matches already backed up are not fetched again
    before = len(calls)
    with pytest.raises(BlockedError):
        pipeline.update(db, BlockedFetcher, top=0, retries=0, backoff=0, failsafe=failsafe)
    assert len(calls) == before

    # HLTV is back: the backup row is replaced by the full HLTV scrape
    hltv_page = {"https://www.hltv.org/matches/2398326/iowa-stormboar-vs-without-a-roof": load("match_tyloo_9z.html")}
    db.matches.clear()
    pipeline.scrape_queue(db, lambda: FakeFetcher(hltv_page), retries=0, failsafe=failsafe)
    assert db.sources[2398326] == "hltv"


def test_failsafe_never_stores_a_match_with_missing_stats():
    """2026-10-14: HLTV blocked FURIA vs BetBoom minutes after the match, and the backup API gave
    every player row without kills, deaths or rating. Storing that left the match without kills
    for the graders until HLTV was read again; it now waits for HLTV instead."""
    from dataclasses import replace

    db = FakeDb()
    client, _ = fake_api()
    complete = client.match(2398326)
    stripped = replace(complete, player_stats=[replace(s, k=None, d=None, rating=None) for s in complete.player_stats])
    client.match = lambda match_id: stripped
    failsafe = pipeline.Failsafe(db, client)
    assert failsafe.match(2398326) is False
    assert 2398326 not in db.sources and not db.matches

    client.match = lambda match_id: complete                 # complete backup data is still stored
    assert failsafe.match(2398326) is True and db.sources[2398326] == "cito"


def test_without_failsafe_blocked_hltv_still_raises():
    with pytest.raises(BlockedError):
        pipeline.update(FakeDb(), BlockedFetcher, retries=0, backoff=0)


def test_from_env(monkeypatch):
    monkeypatch.delenv("CITO_API_KEY", raising=False)
    assert cito.CitoClient.from_env() is None
    monkeypatch.setenv("CITO_API_KEY", "k")
    assert cito.CitoClient.from_env().api_key == "k"
