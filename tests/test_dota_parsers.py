"""DLTV (Dota 2) parsers against real dltv.org pages saved in tests/fixtures/dota/."""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timezone

import pytest
from bs4 import BeautifulSoup
from conftest import load

from dota import dltv
from dota.models import Heroes


def utc(*args) -> datetime:
    return datetime(*args, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def finished():
    return dltv.parse_series(load("dota/match_finished.html"))


@pytest.fixture(scope="module")
def finished2():
    return dltv.parse_series(load("dota/match_finished2.html"))


@pytest.fixture(scope="module")
def upcoming_rows():
    return dltv.parse_listing(load("dota/matches.html"))


@pytest.fixture(scope="module")
def result_rows():
    return dltv.parse_listing(load("dota/results.html"))


# ----------------------------------------------------------------- urls / gate


def test_urls():
    assert dltv.matches_url() == "https://dltv.org/matches"
    assert dltv.results_url() == "https://dltv.org/results"
    assert dltv.results_url(1) == "https://dltv.org/results"
    assert dltv.results_url(3) == "https://dltv.org/results?page=3"
    assert dltv.series_url(429156) == "https://dltv.org/matches/429156"
    assert (
        dltv.series_url(429156, "old-blood-vs-troll-division-esports-pro-circuit-season-4")
        == "https://dltv.org/matches/429156/old-blood-vs-troll-division-esports-pro-circuit-season-4"
    )


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://dltv.org/matches/429156/old-blood-vs-troll-division-esports-pro-circuit-season-4", 429156),
        ("https://dltv.org/matches/429164/xtreme-gaming-vs-team-nemesis-dreamleague-season-30#lineups", 429164),
        ("/matches/429077/parivision-vs-aurora-blast-slam-9", 429077),
        ("https://dltv.org/matches/429156", 429156),
        ("429156", 429156),
        ("https://dltv.org/l/p-12/banner_matches/429165", None),
        ("/l/p-12/banner_matches/429165", None),
        ("https://dltv.org/teams/aurora", None),
        ("https://dltv.org/results/2026-11-28", None),
    ],
)
def test_series_id_from_url(url, expected):
    assert dltv.series_id_from_url(url) == expected


GATE = """<!DOCTYPE html><html><head><title>Checking your browser...</title></head>
<body><div id="challenge-data" data-x="1"></div><p>Please wait</p></body></html>"""
GATE2 = "<html><head><title>Please confirm you are human</title></head><body></body></html>"
GATE3 = '<html><head><title>dltv</title></head><body><div id="challenge-data"></div></body></html>'


def test_is_gate():
    assert dltv.is_gate(GATE)
    assert dltv.is_gate(GATE2)
    assert dltv.is_gate(GATE3)
    assert not dltv.is_gate("")
    for name in ("matches", "results", "match_finished", "match_upcoming", "event", "team", "ranking"):
        assert not dltv.is_gate(load(f"dota/{name}.html")), name


@pytest.mark.parametrize(
    "fn",
    [dltv.parse_listing, dltv.parse_series, dltv.parse_event, dltv.parse_team, dltv.parse_ranking],
)
def test_gate_page_raises_parse_error(fn):
    with pytest.raises(dltv.ParseError):
        fn(GATE)
    assert issubclass(dltv.ParseError, ValueError)


def test_wrong_page_type_raises():
    with pytest.raises(dltv.ParseError):
        dltv.parse_series(load("dota/ranking.html"))
    with pytest.raises(dltv.ParseError):
        dltv.parse_ranking(load("dota/team.html"))
    with pytest.raises(dltv.ParseError):
        dltv.parse_listing(load("dota/team.html"))
    # match pages carry a SportsEvent ld+json, which alone must not pass for an event page
    for name in ("match_finished", "match_upcoming"):
        with pytest.raises(dltv.ParseError):
            dltv.parse_event(load(f"dota/{name}.html"))


# ----------------------------------------------------------------- listings


def test_matches_listing_counts(upcoming_rows):
    rows = upcoming_rows
    assert len(rows) == 117
    assert len({r.series_id for r in rows}) == 117
    assert Counter(r.status for r in rows) == {"upcoming": 116, "live": 1}
    assert sum(r.tbd for r in rows) == 68
    assert Counter(r.event for r in rows) == {
        "DreamLeague Season 30": 72,
        "IESF World Esports Championship 2026": 38,
        "Esports Pro Circuit Season 4": 7,
    }
    # every row got an event head (carried forward) whose slug ends the match slug
    assert all(r.event_slug and r.slug.endswith(r.event_slug) for r in rows)
    # orbit ad slider ids (banner_matches 429165..429174) are real matches: listed once, from the list
    ids = [r.series_id for r in rows]
    assert all(ids.count(i) == 1 for i in range(429165, 429175))
    assert all("banner_matches" not in r.url for r in rows)
    # every upcoming row has its scheduled start, without the #lineups suffix in the url
    assert all(r.time is not None for r in rows if r.status == "upcoming")
    assert all("#" not in r.url for r in rows)


def test_matches_live_row(upcoming_rows):
    live = [r for r in upcoming_rows if r.status == "live"]
    assert len(live) == 1
    r = live[0]
    assert r.series_id == 429149
    assert r.url == "https://dltv.org/matches/429149/red-john-vs-hokori-esports-pro-circuit-season-4"
    assert (r.team1, r.team2) == ("Red John", "Hokori")
    assert (r.score1, r.score2) == (1, 0)  # maps won, not current-map kills (33/40)
    assert r.live_map == 2
    assert r.time is None
    assert (r.event, r.event_slug, r.stage, r.format) == (
        "Esports Pro Circuit Season 4",
        "esports-pro-circuit-season-4",
        "Group Stage",
        "bo3",
    )
    assert r.team1_logo.startswith("https://dltv.org/uploads/teams/")


def test_matches_upcoming_rows(upcoming_rows):
    by_id = {r.series_id: r for r in upcoming_rows}
    r = by_id[429164]
    assert (r.team1, r.team2, r.status) == ("Xtreme Gaming", "Team Nemesis", "upcoming")
    assert r.time == utc(2026, 12, 2, 11, 0, 0)
    assert (r.event_slug, r.format) == ("dreamleague-season-30", "bo3")
    assert r.slug == "xtreme-gaming-vs-team-nemesis-dreamleague-season-30"
    assert (r.score1, r.score2) == (None, None)
    # 429177 has no head of its own: it continues 429176's head across a date break
    tbd = by_id[429177]
    assert tbd.tbd and (tbd.team1, tbd.team2) == ("TBD", "TBD")
    assert (tbd.event, tbd.stage, tbd.format) == ("DreamLeague Season 30", "Round 2", "bo3")
    assert tbd.team1_logo is None and tbd.team2_logo is None  # placeholder svg
    # the one bo1 head (IESF)
    assert by_id[429096].format == "bo1"
    assert by_id[429096].event == "IESF World Esports Championship 2026"


def test_results_listing(result_rows):
    rows = result_rows
    assert len(rows) == 40
    assert all(r.status == "finished" for r in rows)
    assert all(r.event and r.stage and r.format for r in rows)  # 8 rows without a head inherit one
    assert Counter(r.format for r in rows) == {"bo3": 37, "bo5": 3}
    assert all(r.slug.endswith(r.event_slug) for r in rows)
    assert Counter(r.event for r in rows) == {
        "Esports Pro Circuit Season 4": 16,  # spec said 15 (its counts summed to 39)
        "Blast Slam 9": 10,
        "EPL World Series: Southeast Asia Season 20": 8,
        "European Pro League Season 41": 6,
    }
    first = rows[0]
    assert first.series_id == 429156
    assert (first.team1, first.team2, first.score1, first.score2) == ("old blood", "Troll Division", 1, 2)
    # results timestamps are series END times (= series_item.ended_at on the match page)
    assert first.time == utc(2026, 12, 1, 18, 11, 19)
    assert first.team1_logo is None
    assert first.team2_logo.startswith("https://dltv.org/uploads/teams/")
    by_id = {r.series_id: r for r in rows}
    assert by_id[429135].time == utc(2026, 11, 30, 21, 35, 39)
    assert (by_id[429135].team1, by_id[429135].team2) == ("Zero Tenacity", "Amaru Gaming")
    assert rows[-1].series_id == 428978
    assert all(r.score1 is not None and r.score2 is not None and r.score1 != r.score2 for r in rows)
    # ordered newest end time first, covering Dec 01 05:44 .. Nov 26 05:44 (end times)
    times = [r.time for r in rows]
    assert times == sorted(times, reverse=True)
    assert times[-1] == utc(2026, 11, 26, 5, 44, 17)


def test_results_pagination():
    p1 = dltv.parse_listing(load("dota/results.html"))
    p2 = dltv.parse_listing(load("dota/results_p2.html"))
    # DLTV ignores ?page=N: page 2 is the same 40 series
    assert [r.series_id for r in p2] == [r.series_id for r in p1]
    assert dltv.has_next_page(load("dota/results.html"))
    assert dltv.next_page_url(load("dota/results.html")) == "https://dltv.org/results/2026-11-28"
    assert not dltv.has_next_page(load("dota/matches.html"))


# ----------------------------------------------------------------- series (finished)


def test_finished_series_header(finished):
    s = finished
    assert s.series_id == 429156
    assert s.slug == "old-blood-vs-troll-division-esports-pro-circuit-season-4"
    assert s.url == "https://dltv.org/matches/429156/old-blood-vs-troll-division-esports-pro-circuit-season-4"
    assert s.status == "finished" and s.finished
    assert s.best_of == 3
    assert (s.team1.team_id, s.team1.name, s.team1.slug, s.team1.tag) == (8337, "old blood", "old-blood", "blood")
    assert (s.team2.team_id, s.team2.name, s.team2.slug, s.team2.tag) == (
        8373,
        "Troll Division",
        "troll-division",
        "Troll",
    )
    assert s.team1.logo is None  # placeholder
    assert (s.score1, s.score2) == (1, 2)
    assert s.started_at == utc(2026, 12, 1, 15, 7, 50)
    assert s.ended_at == utc(2026, 12, 1, 18, 11, 19)
    e = s.event
    assert (e.event_id, e.name, e.slug, e.tier) == (6732, "Esports Pro Circuit Season 4", "esports-pro-circuit-season-4", 7)
    assert (e.stage, e.group, e.league_id) == ("Group Stage (Round-Robin)", "Group B", 20212)
    assert e.league_ids == (20212,)


def test_event_keeps_every_valve_league_id():
    # European Pro League Season 41 lists two Valve leagues and its games are played in the
    # second (OpenDota leagueid 20276), so keep them all, not only steam_ids[0].
    html = load("dota/match_finished.html")
    assert html.count('"steam_ids":["20212"]') == 1
    s = dltv.parse_series(html.replace('"steam_ids":["20212"]', '"steam_ids":["18866","20276"]'))
    assert (s.event.league_id, s.event.league_ids) == (18866, (18866, 20276))


def test_finished_series_players(finished):
    players = finished.players
    assert len(players) == 10
    assert Counter(p.team_id for p in players) == {8337: 5, 8373: 5}
    ark = next(p for p in players if p.player_id == 275)
    assert (ark.nickname, ark.slug, ark.team_id, ark.role, ark.steam_id, ark.full_name, ark.country) == (
        "Ark",
        "ark",
        8337,
        1,
        96189126,
        "Egor Zhabotinskii",
        "ru",
    )
    assert not ark.stand_in
    mikio = next(p for p in players if p.slug == "mikiosora")
    assert mikio.nickname == "mikio`sora"  # slug differs from nickname


def test_finished_games(finished):
    games = finished.games
    assert len(games) == 3
    assert [g.number for g in games] == [1, 2, 3]
    assert [g.map_id for g in games] == [1082660537, 1082660538, 1082660539]
    assert [g.steam_match_id for g in games] == [9113302630, 9113404637, 9113504055]
    assert [g.duration_seconds for g in games] == [2718, 2680, 2234]  # 45:18, 44:40, 37:14
    assert [g.winner_team_id for g in games] == [8337, 8373, 8373]
    g1 = games[0]
    assert (g1.radiant_team_id, g1.dire_team_id) == (8373, 8337)
    assert (g1.radiant_kills, g1.dire_kills) == (56, 50)
    assert g1.first_blood_team_id == 8373
    assert g1.mvp_player_id == 275
    assert g1.started_at == utc(2026, 12, 1, 15, 7, 49)
    assert (games[1].radiant_kills, games[1].dire_kills) == (33, 22)
    # series score agrees with map winners
    assert sum(g.winner_team_id == 8337 for g in games) == finished.score1
    assert sum(g.winner_team_id == 8373 for g in games) == finished.score2


def test_finished_game_players(finished):
    g1 = finished.games[0]
    assert len(g1.players) == 10
    assert all(len(g.players) == 10 for g in finished.games)
    ark = next(p for p in g1.players if p.slug == "ark")
    assert (ark.player_id, ark.team_id, ark.hero, ark.hero_id, ark.role, ark.level) == (275, 8337, "Windranger", 21, 1, 29)
    assert (ark.kills, ark.deaths, ark.assists) == (25, 7, 15)
    assert (ark.net_worth, ark.last_hits, ark.denies, ark.gpm, ark.xpm) == (33232, 405, 2, 779, 1380)
    assert (ark.damage, ark.heal, ark.kill_participation) == (59809, 0, 80.0)
    assert ark.items == ("Power treads", "Mjollnir", "Satanic", "Hydra's Breath", "Sphere", "Black king bar")
    assert ark.neutral_item == "Vile Phial"
    dino = next(p for p in g1.players if p.slug == "dinozavrik")
    assert (dino.hero, dino.kills, dino.deaths, dino.assists) == ("Clinkz", 30, 5, 8)
    assert (dino.net_worth, dino.damage, dino.last_hits, dino.denies, dino.gpm, dino.xpm) == (
        34101, 63464, 363, 21, 812, 1178
    )
    assert dino.backpack == ("Greater Horn of Battle",)
    assert dino.scepter and dino.shard
    sup = next(p for p in g1.players if p.slug == "supremacy")
    assert sup.kill_participation == 62.5  # DLTV shows 63%


@pytest.mark.parametrize("name", ["dota/match_finished.html", "dota/match_finished2.html"])
def test_game_players_match_html_stats_tables(name):
    """The JSON-built lines equal the page's own stats tables (K/D/A, NW, LH/DN, GPM/XPM, hero)."""
    html = load(name)
    series = dltv.parse_series(html)
    soup = BeautifulSoup(html, "html.parser")
    blocks = soup.select("div.map__finished-v2")
    assert len(blocks) == len(series.games) == 3
    for block, game in zip(blocks, series.games):
        assert block["id"] == f"n_map_{game.map_id}"
        assert str(game.steam_match_id) in block.select_one(".map__finished-v2__head small").get_text()
        rows = block.select(".map__finished-v2__other .scores__table .table__body-row")
        assert len(rows) == 10
        by_slug = {p.slug: p for p in game.players}
        for row in rows:
            slug = row.select_one("a.cell__player")["href"].rstrip("/").rsplit("/", 1)[-1]
            p = by_slug[slug]
            cells = [c.get_text(" ", strip=True) for c in row.select(".cell__text")]
            assert cells[0] == f"{p.kills} / {p.deaths} / {p.assists}"
            assert cells[1] == str(p.net_worth)
            assert cells[3] == str(p.damage)
            assert cells[5] == f"{p.last_hits} / {p.denies}"
            assert cells[6] == f"{p.gpm} / {p.xpm}"
            assert row.select_one(".pick[data-tippy-content]")["data-tippy-content"] == p.hero


def test_finished_draft(finished):
    g1 = finished.games[0]
    d = g1.draft
    assert len(d) == 24
    assert [a.order for a in d] == list(range(1, 25))
    assert Counter(a.action for a in d) == {"pick": 10, "ban": 14}
    assert all(a.hero for g in finished.games for a in g.draft)  # every ban named
    assert (d[0].side, d[0].action, d[0].hero, d[0].team_id) == ("dire", "ban", "Chen", 8337)
    assert (d[7].side, d[7].action, d[7].hero) == ("dire", "pick", "Windranger")
    assert (d[8].side, d[8].action, d[8].hero) == ("radiant", "pick", "Techies")
    assert (d[23].side, d[23].action, d[23].hero, d[23].team_id) == ("radiant", "pick", "Clinkz", 8373)
    dire_bans = [a.hero for a in d if a.side == "dire" and a.action == "ban"]
    assert dire_bans == ["Chen", "Io", "Batrider", "Sand King", "Bounty Hunter", "Wraith King", "Luna"]
    rad_bans = [a.hero for a in d if a.side == "radiant" and a.action == "ban"]
    assert rad_bans == ["Beastmaster", "Lycan", "Monkey King", "Shadow Demon", "Magnus", "Phantom Lancer", "Anti-Mage"]
    # picks in the draft are exactly the heroes in the player lines
    assert {a.hero for a in d if a.action == "pick"} == {p.hero for p in g1.players}


def test_draft_matches_html_ban_blocks(finished2):
    soup = BeautifulSoup(load("dota/match_finished2.html"), "html.parser")
    for block, game in zip(soup.select("div.map__finished-v2"), finished2.games):
        groups = block.select(".map__finished-v2__bans > .heroes")
        first_side = "radiant" if game.radiant_team_id == finished2.team1.team_id else "dire"
        second_side = "dire" if first_side == "radiant" else "radiant"
        for side, g in zip((first_side, second_side), groups):
            html_names = [b["data-tippy-content"] for b in g.select(".ban")]
            assert html_names == [a.hero for a in game.draft if a.side == side and a.action == "ban"]


def test_draft_with_external_hero_table(finished):
    heroes = dltv.parse_heroes(load("dota/event.html"))
    s = dltv.parse_series(load("dota/match_finished.html"), heroes=heroes)
    assert [a.hero for a in s.games[0].draft] == [a.hero for a in finished.games[0].draft]


def test_finished_odds(finished, finished2):
    by_key = {(o.platform_id, o.market_code): o for o in finished.odds}
    mw = by_key[(9, 0)]
    assert (mw.market, mw.odds1, mw.odds2, mw.draw) == ("Match Winner", 1.54, 2.222, None)
    assert (by_key[(19, 0)].odds1, by_key[(19, 0)].odds2) == (1.38, 2.8)
    assert by_key[(19, 1)].market == "Map 1 Winner"
    assert by_key[(19, 98)].market is None  # code without a title
    # DLTV's 0.010 placeholder odds are dropped
    assert all((o.odds1 or 2) > 1 and (o.odds2 or 2) > 1 for o in finished.odds)
    assert (19, 50) not in by_key
    total = [o for o in finished2.odds if o.market == "Maps Total 2.5"]
    assert [(o.odds1, o.odds2) for o in total] == [(2.34, 1.53)]
    mw2 = [o for o in finished2.odds if o.market_code == 0]
    assert (1.27, 3.5) in [(o.odds1, o.odds2) for o in mw2]


def test_finished2_aborted_maps_excluded(finished2):
    s = finished2
    assert s.series_id == 429135
    assert (s.team1.name, s.team1.team_id, s.team2.name, s.team2.team_id) == ("Zero Tenacity", 7577, "Amaru Gaming", 8026)
    assert s.team1.tag == "Z10"
    assert (s.score1, s.score2) == (2, 1)
    assert s.started_at == utc(2026, 11, 30, 18, 42, 47)
    assert s.ended_at == utc(2026, 11, 30, 21, 35, 39)
    assert s.event.group == "Group A"
    # the JSON has 5 maps; two aborted ones (status 0) are left out
    assert len(s.games) == 3
    assert [g.number for g in s.games] == [1, 2, 3]
    assert [g.map_id for g in s.games] == [1082660529, 1082660530, 1082660533]
    assert [g.steam_match_id for g in s.games] == [9112331054, 9112404093, 9112478889]
    assert {9112475368, 9112478049}.isdisjoint(g.steam_match_id for g in s.games)
    assert all(len(g.players) == 10 and len(g.draft) == 24 for g in s.games)
    assert all(a.hero for g in s.games for a in g.draft)


def test_series_html_fallback_without_json():
    """With the match-page JSON gone the header still parses from the HTML."""
    soup = BeautifulSoup(load("dota/match_finished.html"), "html.parser")
    soup.select_one('script[data-js-module="match-page"]').decompose()
    s = dltv.parse_series(str(soup))
    assert s.series_id == 429156
    assert s.status == "finished"
    assert (s.team1.name, s.team1.slug, s.team2.name, s.team2.slug) == (
        "old blood", "old-blood", "Troll Division", "troll-division"
    )
    assert (s.score1, s.score2, s.best_of) == (1, 2, 3)
    assert s.started_at == utc(2026, 12, 1, 15, 7, 50)
    assert (s.event.name, s.event.slug) == ("Esports Pro Circuit Season 4", "esports-pro-circuit-season-4")
    assert s.games == ()


def test_parse_series_url_argument():
    s = dltv.parse_series(load("dota/match_finished.html"), url="https://dltv.org/matches/429156")
    assert s.series_id == 429156
    assert s.url.endswith("/matches/429156/old-blood-vs-troll-division-esports-pro-circuit-season-4")


# ----------------------------------------------------------------- series (upcoming)


def test_upcoming_series():
    s = dltv.parse_series(load("dota/match_upcoming.html"))
    assert s.series_id == 429164
    assert s.status == "upcoming" and not s.finished
    assert s.best_of == 3
    assert (s.team1.team_id, s.team1.name, s.team1.tag) == (5992, "Xtreme Gaming", "Xtreme")
    assert (s.team2.team_id, s.team2.name, s.team2.tag) == (7797, "Team Nemesis", "Nemesis")
    assert (s.score1, s.score2) == (0, 0)
    assert s.started_at == utc(2026, 12, 2, 11, 0, 0)
    assert s.ended_at is None
    assert s.games == ()
    e = s.event
    assert (e.event_id, e.name, e.slug, e.tier) == (6671, "DreamLeague Season 30", "dreamleague-season-30", 3)
    assert e.stage == "Group Stage (Swiss)"
    assert "Round 1" in e.group
    # no series_players yet: the teams' current rosters
    assert len(s.players) == 10
    assert {p.player_id for p in s.players if p.team_id == 5992} == {593, 660, 793, 5813, 21141}
    narman = next(p for p in s.players if p.player_id == 3992)
    assert (narman.nickname, narman.slug, narman.team_id) == ("NARMAN", "hustla", 7797)
    assert len(s.odds) >= 1
    mw = [o for o in s.odds if o.market == "Match Winner"]
    assert mw and all(o.odds1 > 1 and o.odds2 > 1 for o in mw)


# ----------------------------------------------------------------- heroes


def test_parse_heroes():
    ev = dltv.parse_heroes(load("dota/event.html"))
    assert len(ev.by_dltv_id) == 127 and len(ev.by_steam_id) == 127
    # DLTV ids are offset from Valve ids
    assert ev.by_dltv_id[53] == "Lifestealer" and ev.by_steam_id[54] == "Lifestealer"
    assert ev.by_dltv_id[54] == "Dark Seer" and ev.by_steam_id[55] == "Dark Seer"
    # the listing's hero table is keyed by STEAM id and must not fill the DLTV-id map
    ls = dltv.parse_heroes(load("dota/matches.html"))
    assert ls.by_dltv_id == {}
    assert len(ls.by_steam_id) == 127
    assert ls.by_steam_id[53] == "Nature's Prophet"
    assert ls.by_steam_id[1] == "Anti-Mage"
    mp = dltv.parse_heroes(load("dota/match_finished.html"))
    assert mp.by_dltv_id[21] == "Windranger"
    assert mp.by_dltv_id[55] == "Clinkz"
    assert isinstance(dltv.parse_heroes("<html></html>"), Heroes)


# ----------------------------------------------------------------- event / team / ranking


def test_parse_event():
    e = dltv.parse_event(load("dota/event.html"))
    assert (e.event_id, e.name, e.slug) == (6671, "DreamLeague Season 30", "dreamleague-season-30")
    assert e.tier == 3  # A-Tier
    assert (e.start_date, e.end_date) == (date(2026, 12, 2), date(2026, 12, 13))
    assert e.prize_pool_usd == 750000
    assert e.location == "Europe"
    assert len(e.teams) == 24
    assert (e.teams[0].name, e.teams[0].slug) == ("Team Yandex", "team-yandex")
    assert "rise" in {t.slug for t in e.teams}
    # 72 Swiss + 14 playoff series, sidebar duplicates ignored
    assert len(e.series_ids) == 86
    assert len(set(e.series_ids)) == 86
    assert e.series_ids[0] == 429164
    assert set(range(429236, 429250)) <= set(e.series_ids)


def test_parse_team():
    t = dltv.parse_team(load("dota/team.html"))
    assert (t.team.team_id, t.team.name, t.team.slug, t.team.country) == (7051, "Aurora", "aurora", "ru")
    assert t.team.logo.startswith("https://dltv.org/uploads/teams/")
    roster = t.roster
    assert [p.nickname for p in roster] == ["skiter", "Mikoto", "Ws", "Mira", "Kaori"]  # coach kpii left out
    assert [p.role for p in roster] == [1, 2, 3, 4, 5]
    assert [p.country for p in roster] == ["sk", "id", "my", "ua", "ua"]
    mikoto = roster[1]
    assert (mikoto.player_id, mikoto.slug, mikoto.team_id) == (868, "mikoto", 7051)
    assert roster[0].full_name == "Oliver Lepko"
    assert {p.player_id for p in roster} == {299, 868, 40004, 22907, 23546}
    assert t.recent_series_ids == (429077, 429071, 429083, 429064)


def test_parse_ranking():
    teams = dltv.parse_ranking(load("dota/ranking.html"))
    assert len(teams) == 50
    assert [t.rank for t in teams] == list(range(1, 51))
    first = teams[0]
    assert (first.name, first.slug, first.points) == ("Team Yandex", "team-yandex", 1852)
    assert teams[-1].points == 9
    anchors = next(t for t in teams if t.slug == "4-anchors-ilmeria")
    assert anchors.name == "4 Anchors + Ilmeria"
    assert all(t.team_id is None and t.country is None for t in teams)  # not on this page
