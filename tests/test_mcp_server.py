"""The prop grader's MCP server: the tools' work on fixture pages (no browser, no network)."""

import contextlib

import pytest
from conftest import FakeFetcher, load
from test_mapstats import MATCH, OVERVIEW, _k27

from hltv_scraper import mcp_server, pipeline
from hltv_scraper.browser import BlockedError

MATCH_URL = "https://www.hltv.org/matches/2398978/k27-vs-metizport-x"
MAP_URL = "https://www.hltv.org/stats/matches/mapstatsid/240943/k27-vs-metizport"


def service(pages, db=None):
    return mcp_server.Service(lambda: FakeFetcher(pages), (lambda: contextlib.nullcontext(db)) if db is not None else None)


class Refusing(FakeFetcher):
    def get(self, url, wait_for=None):
        self.requested.append(url)
        raise BlockedError(f"HTTP 403 / Cloudflare challenge for {url}")


def test_read_map_headshots_and_match():
    s = service({MAP_URL: load(OVERVIEW), MATCH_URL: load(MATCH)})
    got = s.read_map_headshots(MAP_URL)
    assert len(got["players"]) == 10 and got["rounds"] == 24
    assert all(0 <= p["headshots"] <= p["kills"] for p in got["players"])
    assert sum(p["headshots"] for p in got["players"]) > 0 and {p["team"] for p in got["players"]} == {"K27", "Metizport"}

    match = s.read_match(MATCH_URL)
    assert match["match_id"] == 2398978 and match["teams"] == ["K27", "Metizport"]
    assert [m["map"] for m in match["maps"]] == ["Nuke", "Mirage", "Cache"]
    assert match["maps"][0]["map_stats_url"].startswith("https://www.hltv.org/stats/matches/mapstatsid/240943/")
    with pytest.raises(ValueError, match="hltv.org"):
        s.read_map_headshots("https://example.com/stats")


def test_a_refused_page_is_reported_not_raised():
    s = mcp_server.Service(lambda: Refusing({}))
    assert s.read_map_headshots(MAP_URL)["refused"] is True
    assert s.read_match(MATCH_URL)["refused"] is True and s.upcoming_matches()["refused"] is True
    with pytest.raises(RuntimeError, match="HLTV_DB_DSN"):
        s.headshot_status()


def test_upcoming_matches():
    got = service({pipeline.MATCHES_URL: load("upcoming_real.html")}).upcoming_matches(limit=5)
    assert len(got["matches"]) == 5 and got["listed"] > 5
    assert {"match_id", "team1", "team2", "time", "url"} <= set(got["matches"][0])


def test_fill_missing_headshots_stores_only_what_passes_the_kills_guard(db):
    m, nuke = _k27(db)
    url = pipeline.HLTV + nuke.mapstats_url
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date = current_date")
    status = service({}, db).headshot_status()
    assert status["maps_without_headshots"] == 3 and status["scans"] == {"refused_in_a_row": 0}
    assert {r["map"] for r in status["newest"]} == {"Nuke", "Mirage", "Cache"}

    got = service({url: load(OVERVIEW)}, db).fill_missing_headshots()     # Mirage / Cache pages are not served
    assert (got["asked_for"], got["stored"], got["refused"]) == (3, 1, 0)
    assert got["not_stored"] == 2 and got["maps_still_without_headshots"] == 2
    assert db.frame("SELECT count(*) AS n FROM map_headshots")["n"][0] == 10


def test_fill_missing_headshots_stops_after_two_refusals_and_leaves_the_scans_pause_alone(db):
    _k27(db)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE match_overview SET date = current_date")
    fetchers = []

    def factory():
        fetchers.append(Refusing({}))
        return fetchers[-1]

    got = mcp_server.Service(factory, lambda: contextlib.nullcontext(db)).fill_missing_headshots()
    assert (got["stored"], got["refused"]) == (0, 2) and len(fetchers[0].requested) == 2
    assert "stopped asking" in got["notes"][-1]
    assert db.get_state("refused:overview") is None and db.frame("SELECT count(*) AS n FROM map_headshots")["n"][0] == 0


def test_the_server_lists_its_tools():
    pytest.importorskip("mcp")
    import asyncio

    server = mcp_server.build_server(service({}))
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {"headshot_status", "fill_missing_headshots", "read_map_headshots", "read_match", "upcoming_matches"}
