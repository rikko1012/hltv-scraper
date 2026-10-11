from datetime import date

import pytest

from conftest import load
from hltv_scraper.parsers import MatchParseError, parse_fantasy, parse_match, parse_rankings, parse_results
from hltv_scraper.parsers.common import canonical_map_name, parse_number


def test_rankings():
    teams = parse_rankings(load("rankings.html"))
    assert [(t.rank, t.team_id, t.name, t.points) for t in teams] == [
        (1, 9565, "Vitality", 2003),
        (2, 7020, "Spirit", 1999),  # id from a /stats/teams/ link
        (3, 9996, "9z", 1500),
        (4, None, "TYLOO", 1400),  # no link at all: resolved by name later
    ]


def test_results_dedupes_featured_and_flags_forfeits():
    results = parse_results(load("results.html"))
    assert [r.match_id for r in results] == [2394892, 2394890, 2394880]
    first = results[0]
    assert (first.team1, first.score1, first.team2, first.score2) == ("TYLOO", 0, "9z", 2)
    assert first.event == "IEM Cologne Major 2026 Stage 2"
    assert first.url == "https://www.hltv.org/matches/2394892/tyloo-vs-9z-iem-cologne-major-2026-stage-2"
    assert first.format == "bo3" and not first.is_forfeit
    assert results[1].format == "nuke" and not results[1].is_forfeit  # bo1: round score
    assert results[2].is_forfeit


@pytest.fixture(scope="module")
def match():
    return parse_match(load("match_tyloo_9z.html"), 2394892)


def test_match_header(match):
    assert match.date == date(2026, 6, 8)
    assert match.event == "IEM Cologne Major 2026 Stage 2"
    assert (match.team1.team_id, match.team1.name) == (4863, "TYLOO")
    assert (match.team2.team_id, match.team2.name) == (9996, "9z")


def test_match_scores(match):
    scores = {(s.team_id, s.map, s.side): s.score for s in match.scores}
    assert scores[(4863, "All", "total")] == 0
    assert scores[(9996, "All", "total")] == 2
    assert scores[(4863, "Overpass", "total")] == 10
    assert scores[(9996, "Overpass", "total")] == 13
    assert scores[(4863, "Inferno", "total")] == 6
    assert scores[(9996, "Inferno", "total")] == 13
    # halves add up to the map score
    for team in (4863, 9996):
        for m in ("Overpass", "Inferno"):
            assert scores[(team, m, "ct")] + scores[(team, m, "t")] == scores[(team, m, "total")]


def test_match_player_stats(match):
    assert len(match.players) == 10
    assert match.players[19645] == "JamYoung"
    # 10 players x (All + 2 maps) x (total, ct, t)
    assert len(match.player_stats) == 90
    assert {s.map for s in match.player_stats} == {"All", "Overpass", "Inferno"}
    row = next(s for s in match.player_stats if s.player_id == 19645 and s.map == "All" and s.side == "total")
    assert (row.team_id, row.k, row.d, row.ek, row.ed) == (4863, 26, 33, 26, 33)
    assert (row.round_swing, row.adr, row.eadr, row.kast, row.ekast, row.rating) == (1.26, 86.4, 84.3, 76.2, 71.5, 1.06)
    assert all(s.rating is not None and s.k is not None for s in match.player_stats)
    assert {s.team_id for s in match.player_stats} == {4863, 9996}


def test_match_team_countries(match):
    # the flag next to each team in the match header
    assert (match.team1.country_name, match.team2.country_name) == ("China", "South America")


def test_match_team_country_code():
    from hltv_scraper.parsers.match import _flag
    from bs4 import BeautifulSoup
    soup = BeautifulSoup('<div class="teamsBox"><div class="team"><img alt="Russia" src="/img/static/flags/300x200/RU.png" '
                         'class="team1" title="Russia"><div class="team1-gradient"><a href="/team/1/x"></a></div></div></div>',
                         "html.parser")
    assert _flag(soup, soup.select_one(".team1-gradient"), "team1-gradient") == ("RU", "Russia")


def test_match_lan_or_online():
    from hltv_scraper.parsers.match import _lan
    from bs4 import BeautifulSoup
    assert _lan(BeautifulSoup('<div class="preformatted-text">Best of 3 (LAN)</div>', "html.parser")) is True
    assert _lan(BeautifulSoup('<div class="preformatted-text">Best of 3 (Online) * Playoffs</div>', "html.parser")) is False
    assert _lan(BeautifulSoup("<div>nothing</div>", "html.parser")) is None


def test_events_lan_or_online():
    from hltv_scraper.parsers import parse_events
    ev = {e.event_id: e for e in parse_events(load("events.html"))}
    assert ev[8244].lan is True and ev[8244].name == "ESL Pro League Season 24"   # ongoing, LAN marker
    assert ev[9374].lan is False                                                 # ongoing, no marker
    assert ev[8932].lan is True and ev[8932].location == "Malta"                  # big upcoming event
    assert ev[9428].lan is True                                                  # "Local LAN"
    assert ev[9500].lan is False                                                 # "Online"
    assert ev[9501].lan is False                                                 # "Atlanta" is not a LAN


def test_match_without_teams_raises():
    with pytest.raises(MatchParseError):
        parse_match("<html><body>Just a moment...</body></html>", 1)


def test_fantasy():
    picks = parse_fantasy(load("fantasy.html"))
    assert {p.fantasy_id for p in picks} == {612}
    assert picks[0].title == "IEM Cologne Major 2026 Stage 2"
    assert [(p.team, p.player_id, p.player_name, p.cost) for p in picks] == [
        ("TYLOO", 19645, "JamYoung", 185),
        ("TYLOO", 21621, "Moseyuh", 170),
        ("9z", 12092, "max", 200),
        ("Unknown Five", 99999, "ghost", 150),
    ]


@pytest.mark.parametrize("raw,expected", [("anb", "Anubis"), ("Dust2", "Dust 2"), ("de_mirage", "Mirage"), ("New Map", "New Map")])
def test_map_names(raw, expected):
    assert canonical_map_name(raw) == expected


@pytest.mark.parametrize("raw,expected", [("+2.33%", 2.33), ("-1.35%", -1.35), ("76.8%", 76.8), ("-", None), ("1,234", 1234.0)])
def test_parse_number(raw, expected):
    assert parse_number(raw) == expected


def test_match_map_order_and_mapstats_ids(match):
    from hltv_scraper.models import MapPlayed
    assert match.maps == [   # start_ct: TYLOO started Overpass on CT, 9z Inferno; no veto box on this page
        MapPlayed("Overpass", 1, 231120, "/stats/matches/mapstatsid/231120/tyloo-vs-9z", start_ct=match.team1.team_id),
        MapPlayed("Inferno", 2, 231123, "/stats/matches/mapstatsid/231123/9z-vs-tyloo", start_ct=match.team2.team_id),
    ]


MAPSTATS = """<table class="stats-table totalstats"><thead><tr><th>Team</th><th>K (hs)</th></tr></thead><tbody>
<tr><td class="st-player"><a href="/stats/players/20709/r3salt">r3salt</a></td>
<td class="st-kills traditional-data">17<span class="gtSmartphone-only"> (9)</span></td>
<td class="st-kills eco-adjusted-data hidden">15<span> (8)</span></td></tr>
<tr><td class="st-player"><a href="/stats/players/18287/n0rb3r7">n0rb3r7</a></td>
<td class="st-kills traditional-data">13 (6)</td></tr></tbody></table>
<table class="stats-table ctstats hidden"><tbody><tr><td class="st-player"><a href="/stats/players/20709/r3salt">r3salt</a></td>
<td class="st-kills">8 (4)</td></tr></tbody></table>"""


def test_mapstats_headshots():
    from hltv_scraper.models import MapHeadshots
    from hltv_scraper.parsers import parse_mapstats
    assert parse_mapstats(MAPSTATS) == [MapHeadshots(20709, 17, 9), MapHeadshots(18287, 13, 6)]


def test_mapstats_layout_change_raises():
    from hltv_scraper.parsers import parse_mapstats
    from hltv_scraper.parsers.mapstats import MapStatsParseError
    with pytest.raises(MapStatsParseError):
        parse_mapstats("<table class='stats-table'><tr><td>nothing</td></tr></table>")
