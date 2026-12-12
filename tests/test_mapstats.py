"""Map-stats pages (real, trimmed): scoreboard detail per side, round history, economy; vetoes and
starting sides from the match page; storage, todo lists and coverage."""
from collections import Counter

import pytest
from conftest import load

from hltv_scraper.parsers import parse_economy, parse_mapstats, parse_mapstats_detail, parse_match
from hltv_scraper.parsers.economy import EconomyParseError
from hltv_scraper.parsers.mapstats import MapStatsParseError

OVERVIEW = "mapstats_k27_metizport_nuke.html"   # K27 11-13 Metizport, Nuke, 2026-10-07 (mapstatsid 240943)
ECONOMY = "economy_k27_metizport_nuke.html"
MATCH = "match_k27_metizport.html"
OVERTIME = "mapstats_imperial_shinden_ot.html"           # Imperial 16-14 ShindeN, one overtime (mapstatsid 242650)
DOUBLE_OT = "mapstats_sinners_eternalfire_2ot.html"     # SINNERS 19-16 Eternal Fire, two overtimes (mapstatsid 242644)


def test_scoreboard_detail_per_side():
    d = parse_mapstats_detail(load(OVERVIEW))
    assert len(d.players) == 30 and len(d.headshots) == 10                 # 10 players x total / ct / t
    qw = next(p for p in d.players if p.player_id == 24725 and p.side == "total")
    assert (qw.team, qw.k, qw.hs, qw.a, qw.fa, qw.d, qw.td) == ("K27", 22, 15, 6, 0, 16, 5)
    assert (qw.ok, qw.od, qw.mk, qw.clutches, qw.kast, qw.adr, qw.swing, qw.rating) == (2, 3, 6, 0, 79.2, 98.7, 1.11, 1.45)
    assert (qw.ek, qw.ehs, qw.ed, qw.etd, qw.eok, qw.eod, qw.ekast, qw.eadr) == (22, 15, 17, 5, 2, 3, 77.8, 96.7)
    ct = next(p for p in d.players if p.player_id == 24725 and p.side == "ct")
    t = next(p for p in d.players if p.player_id == 24725 and p.side == "t")
    assert ct.k + t.k == qw.k and ct.hs + t.hs == qw.hs
    assert sum(p.k for p in d.headshots if p.player_id in {x.player_id for x in d.players if x.team == "K27"}) == 77
    assert parse_mapstats(load(OVERVIEW)) == d.headshots                   # what the grader settles on


def test_round_history():
    d = parse_mapstats_detail(load(OVERVIEW))
    assert len(d.rounds) == 24 and [r.round for r in d.rounds] == list(range(1, 25))
    assert Counter(r.winner for r in d.rounds) == {"Metizport": 13, "K27": 11}
    assert [r.half for r in d.rounds] == [1] * 12 + [2] * 12
    first = d.rounds[0]
    assert (first.winner, first.winner_side, first.win_type) == ("Metizport", "t", "elimination")   # K27 started CT
    assert Counter(r.win_type for r in d.rounds) == {"elimination": 17, "bomb": 4, "defuse": 2, "time": 1}
    assert all(r.winner_side == ("ct" if (r.winner == "K27") == (r.half == 1) else "t") for r in d.rounds)


def test_round_history_with_overtime():
    """2026-10-23: an overtime map has a second round-history box (3-round halves); the parser
    gave up on its 4 team rows and stored no rounds for any overtime map."""
    d = parse_mapstats_detail(load(OVERTIME))
    assert [r.round for r in d.rounds] == list(range(1, 31))
    assert Counter(r.winner for r in d.rounds) == {"Imperial": 16, "ShindeN": 14}
    assert [r.half for r in d.rounds] == [1] * 12 + [2] * 12 + [3] * 3 + [4] * 3
    assert [(r.round, r.winner, r.winner_side) for r in d.rounds[24:]] == [
        (25, "ShindeN", "t"), (26, "Imperial", "ct"), (27, "Imperial", "ct"),
        (28, "Imperial", "t"), (29, "ShindeN", "ct"), (30, "Imperial", "t")]

    d = parse_mapstats_detail(load(DOUBLE_OT))
    assert len(d.rounds) == 35 and Counter(r.winner for r in d.rounds) == {"SINNERS": 19, "Eternal Fire": 16}
    assert Counter(r.half for r in d.rounds) == {1: 12, 2: 12, 3: 3, 4: 3, 5: 3, 6: 2}   # won 19-16 two rounds in


def test_round_history_must_add_up():
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(load(OVERTIME), "html.parser")
    soup.select(".round-history-overtime .round-history-outcome[title]")[1]["title"] = "15-13"   # 13-13 on the page
    with pytest.raises(MapStatsParseError, match="running score"):
        parse_mapstats_detail(str(soup))
    soup = BeautifulSoup(load(OVERTIME), "html.parser")
    soup.select(".round-history-overtime .round-history-team-row")[1].decompose()
    with pytest.raises(MapStatsParseError, match="1 team rows"):                 # never silently no rounds
        parse_mapstats_detail(str(soup))


def test_economy_rounds():
    rows = parse_economy(load(ECONOMY))
    assert len(rows) == 48 and {r.team for r in rows} == {"K27", "Metizport"}
    k27 = [r for r in rows if r.team == "K27"]
    # HLTV's own breakdown for K27: pistol 2 (1 won), eco 1 (0), half-buy 5 (2), full buy 16 (8)
    assert {b: (sum(1 for r in k27 if r.buy == b), sum(1 for r in k27 if r.buy == b and r.won))
            for b in ("pistol", "eco", "half_buy", "full_buy")} == {"pistol": (2, 1), "eco": (1, 0), "half_buy": (5, 2), "full_buy": (16, 8)}
    assert rows[0] .equipment == 4000 and rows[0].side == "ct" and not rows[0].won
    assert [r.side for r in k27] == ["ct"] * 12 + ["t"] * 12
    assert sum(r.won for r in rows) == 24                                  # one winner per round
    d = parse_mapstats_detail(load(OVERVIEW))
    assert [r.winner for r in d.rounds] == [next(x.team for x in rows if x.round == r.round and x.won) for r in d.rounds]


def test_round_history_with_empty_trailing_slots():
    """A 13-9 map: the second half's row still has 12 slots, the last ones empty on both rows."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(load(OVERVIEW), "html.parser")
    for row in soup.select(".round-history-team-row"):
        for img in row.select(".round-history-outcome")[-2:]:
            img["src"] = "/img/static/scoreboard/emptyHistory.svg"
            img["title"] = ""
    d = parse_mapstats_detail(str(soup))
    assert len(d.rounds) == 22 and d.rounds[-1].round == 22
    rows = soup.select(".round-history-team-row")
    rows[0].select(".round-history-outcome")[-1]["src"] = "/img/static/scoreboard/ct_win.svg"   # a gap in the middle
    with pytest.raises(MapStatsParseError, match="later rounds"):
        parse_mapstats_detail(str(soup))


def test_parsers_reject_other_pages():
    with pytest.raises(MapStatsParseError):
        parse_mapstats_detail("<html><title>Just a moment...</title></html>")
    with pytest.raises(EconomyParseError):
        parse_economy("<html><body><div>no tables</div></body></html>")


def test_veto_picks_and_starting_sides():
    m = parse_match(load(MATCH), 2398978)
    k27, metiz = m.team1.team_id, m.team2.team_id
    assert [(v.step, v.team_id, v.action, v.map) for v in m.vetoes] == [
        (1, metiz, "removed", "Dust 2"), (2, k27, "removed", "Inferno"), (3, metiz, "picked", "Nuke"),
        (4, k27, "picked", "Mirage"), (5, k27, "removed", "Ancient"), (6, metiz, "removed", "Anubis"),
        (7, None, "leftover", "Cache")]
    assert [(x.number, x.map, x.start_ct, x.picked_by) for x in m.maps] == [
        (1, "Nuke", k27, metiz), (2, "Mirage", metiz, k27), (3, "Cache", metiz, None)]
    old = parse_match(load("match_tyloo_9z.html"), 2394892)                # a page without a veto box
    assert old.vetoes == [] and [x.start_ct for x in old.maps] == [old.team1.team_id, old.team2.team_id]


# ---------------------------------------------------------------- database + pipeline

def _k27(db):
    """The K27 vs Metizport match (Nuke, Mirage, Cache) with the Nuke scoreboard's kills as the
    match page stores them, so the overview page passes the kills check."""
    m = parse_match(load(MATCH), 2398978)
    db.save_match(m)
    d = parse_mapstats_detail(load(OVERVIEW))
    teams = {m.team1.name: m.team1.team_id, m.team2.name: m.team2.team_id}
    with db.con, db.con.cursor() as cur:
        mapid = db._map_id(cur, "Nuke")
        for p in d.players:
            if p.side != "total":
                continue
            cur.execute("INSERT INTO players (playerid, name) VALUES (%s, %s) ON CONFLICT DO NOTHING", (p.player_id, f"p{p.player_id}"))
            cur.execute("INSERT INTO player_stats (matchid, playerid, teamid, mapid, sideid, k) VALUES (%s, %s, %s, %s, 0, %s)",
                        (m.match_id, p.player_id, teams[p.team], mapid, p.k))
    return m, next(x for x in m.maps if x.map == "Nuke")


def test_vetoes_and_sides_are_stored(db):
    m, nuke = _k27(db)
    k27, metiz = m.team1.team_id, m.team2.team_id
    assert db.frame("SELECT * FROM player_series")["maps_in_series"].tolist() == [3] * 10
    for _ in range(2):   # a re-save keeps one copy
        db.save_match(m)
    v = db.frame("SELECT step, teamid, action, mp.name AS map FROM map_vetoes v JOIN maps mp USING (mapid) ORDER BY step")
    assert v["action"].tolist() == ["removed", "removed", "picked", "picked", "removed", "removed", "leftover"]
    assert v["map"].tolist()[2:4] == ["Nuke", "Mirage"] and v["teamid"].tolist()[2:4] == [metiz, k27]
    mm = db.frame("SELECT number, start_ct, coalesce(picked_by, 0) AS picked_by FROM match_maps ORDER BY number")
    assert mm.values.tolist() == [[1, k27, metiz], [2, metiz, k27], [3, metiz, 0]]   # Cache: the decider


def test_overview_and_economy_pages_are_stored(db):
    from conftest import FakeFetcher

    from hltv_scraper import pipeline

    m, nuke = _k27(db)
    url = pipeline.HLTV + nuke.mapstats_url
    pages = {url: load(OVERVIEW), pipeline.economy_url(url): load(ECONOMY)}   # Mirage / Cache pages: not served
    assert len(db.mapstats_todo("overview")) == 3 and len(db.mapstats_todo("economy")) == 3

    assert pipeline.scrape_mapstats(db, lambda: FakeFetcher(pages), "overview", give_up_after=99) == (1, 2)
    assert db.frame("SELECT count(*) AS n FROM map_player_stats")["n"][0] == 30
    assert db.frame("SELECT count(*) AS n FROM map_headshots")["n"][0] == 10
    rounds = db.frame("SELECT round, half, winnerid, winner_side, win_type FROM map_rounds ORDER BY round")
    assert len(rounds) == 24 and rounds["winnerid"].tolist()[:2] == [m.team2.team_id] * 2 and rounds["win_type"].tolist()[1] == "bomb"
    qw = db.frame("SELECT s.name AS side, k, hs, ok, od, td, mk, kast, rating, teamid FROM map_player_stats "
                  "JOIN sides s USING (sideid) WHERE playerid = 24725 ORDER BY sideid").set_index("side")
    assert qw.loc["total", ["k", "hs", "ok", "od", "td", "mk", "kast", "rating"]].tolist() == [22, 15, 2, 3, 5, 6, 79.2, 1.45]
    assert qw.loc["total", "teamid"] == m.team1.team_id and qw.loc["ct", "k"] + qw.loc["t", "k"] == 22
    pg = db.frame("SELECT kind, parser_version, length(html_gz) AS size FROM mapstats_pages")
    assert pg.values.tolist()[0][:2] == ["overview", 2] and pg["size"][0] > 1000      # archived for re-reads
    assert [t[1] for t in db.mapstats_todo("overview")] == []                        # the other two wait after failing
    assert db.frame("SELECT kind, attempts FROM mapstats_page_status ORDER BY mapstatsid")["attempts"].tolist() == [1, 1]

    assert pipeline.scrape_mapstats(db, lambda: FakeFetcher(pages), "economy", give_up_after=99) == (1, 2)
    eco = db.frame("SELECT round, teamid, side, equipment, buy, won FROM map_round_economy ORDER BY round, teamid")
    assert len(eco) == 48 and eco["won"].sum() == 24
    assert eco[eco["round"] == 1].sort_values("teamid")["buy"].tolist() == ["pistol", "pistol"]
    assert eco[(eco["round"] == 1) & (eco["teamid"] == m.team1.team_id)][["side", "equipment", "won"]].values.tolist() == [["ct", 4000, False]]
    cov = db.mapstats_coverage()
    assert (cov["maps"], cov["overview_read"], cov["economy_read"], cov["maps_with_rounds"], cov["pages_failing"],
            cov["maps_with_start_side"], cov["matches_with_veto"]) == (3, 1, 1, 1, 4, 3, 1)


def test_pages_downloaded_side_by_side_are_checked_and_stored_the_same(db):
    """A history backfill downloads several pages at once; each is still checked against the
    match page and stored (or marked failed) exactly as when read one by one."""
    from conftest import FakeFetcher

    from hltv_scraper import pipeline

    m, nuke = _k27(db)
    url = pipeline.HLTV + nuke.mapstats_url
    pages = {url: load(OVERVIEW), pipeline.economy_url(url): load(ECONOMY)}   # Mirage / Cache: not served
    for kind in ("overview", "economy"):
        assert pipeline.scrape_mapstats(db, lambda: FakeFetcher(pages), kind, give_up_after=99, workers=3) == (1, 2)
    assert db.frame("SELECT count(*) AS n FROM map_headshots")["n"][0] == 10
    assert db.frame("SELECT count(*) AS n FROM map_round_economy")["n"][0] == 48
    assert db.frame("SELECT count(*) AS n FROM mapstats_page_status")["n"][0] == 4      # the misses wait to retry


def test_economy_page_must_add_up_to_the_score(db):
    from conftest import FakeFetcher

    from hltv_scraper import pipeline

    m, nuke = _k27(db)
    url = pipeline.economy_url(pipeline.HLTV + nuke.mapstats_url)
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(load(ECONOMY), "html.parser")
    soup.select("table.equipment-categories")[-1].decompose()                  # half-loaded: the second half is missing
    html = str(soup)
    assert pipeline.scrape_mapstats(db, lambda: FakeFetcher({url: html}), "economy", give_up_after=99) == (0, 3)
    assert db.frame("SELECT count(*) AS n FROM map_round_economy")["n"][0] == 0
    assert "rounds on the economy page" in db.frame("SELECT last_error FROM mapstats_page_status WHERE mapstatsid = %(s)s",
                                                     {"s": nuke.mapstats_id})["last_error"][0]


def test_economy_page_of_an_overtime_map_stops_at_regulation(db):
    """HLTV's economy page lists the 24 regulation rounds only (the overtime rounds are on the
    overview page), so 24 economy rounds on a map that went to overtime are complete, while a
    page with fewer rounds than the score is still a half-loaded page."""
    from conftest import FakeFetcher

    from hltv_scraper import pipeline

    m, nuke = _k27(db)
    url = pipeline.economy_url(pipeline.HLTV + nuke.mapstats_url)
    with db.con, db.con.cursor() as cur:
        mapid = db._map_id(cur, "Nuke")
        cur.execute("UPDATE matches SET score = 16 WHERE matchid = %s AND mapid = %s AND sideid = 0 AND teamid = %s",
                    (m.match_id, mapid, m.team1.team_id))
        cur.execute("UPDATE matches SET score = 12 WHERE matchid = %s AND mapid = %s AND sideid = 0 AND teamid = %s",
                    (m.match_id, mapid, m.team2.team_id))
    assert db.map_rounds_played(m.match_id, mapid) == 28
    assert pipeline.scrape_mapstats(db, lambda: FakeFetcher({url: load(ECONOMY)}), "economy", give_up_after=99) == (1, 2)
    assert db.frame("SELECT count(DISTINCT round) AS n FROM map_round_economy")["n"][0] == 24


def test_a_full_database_keeps_storing_stats_without_the_pages(db, monkeypatch):
    """Past the archive limit the stats of a page are stored but not the page itself, so a filling
    disk never stops the writes CS2 Scout reads; the health check warns."""
    from conftest import FakeFetcher

    from hltv_scraper import db as dbmod
    from hltv_scraper import pipeline
    from hltv_scraper.validate import health_check

    monkeypatch.setattr(dbmod, "ARCHIVE_LIMIT_BYTES", 1)
    monkeypatch.setattr(dbmod, "_archive_room_cache", {"checked": None, "ok": True})
    m, nuke = _k27(db)
    url = pipeline.HLTV + nuke.mapstats_url
    pipeline.scrape_mapstats(db, lambda: FakeFetcher({url: load(OVERVIEW)}), "overview", give_up_after=99)
    assert db.frame("SELECT count(*) AS n FROM map_headshots")["n"][0] == 10                 # stats stored
    pg = db.frame("SELECT html_gz IS NULL AS no_page FROM mapstats_pages WHERE mapstatsid = %(s)s", {"s": nuke.mapstats_id})
    assert pg["no_page"].tolist() == [True]                                                   # page not kept
    assert nuke.mapstats_id not in [t[1] for t in db.mapstats_todo("overview")]              # and not read again
    assert {r["check"]: r["count"] for r in health_check(db)}["database_size"] == 1


def test_archived_pages_are_reread_by_a_newer_parser(db, monkeypatch):
    from conftest import FakeFetcher

    from hltv_scraper import parsers, pipeline

    m, nuke = _k27(db)
    url = pipeline.HLTV + nuke.mapstats_url
    pipeline.scrape_mapstats(db, lambda: FakeFetcher({url: load(OVERVIEW)}), "overview", give_up_after=99)
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM map_rounds")                               # pretend the old parser missed them
    monkeypatch.setitem(parsers.MAPSTATS_VERSIONS, "overview", 3)
    assert nuke.mapstats_id in [t[1] for t in db.mapstats_todo("overview")]   # read by an older version: due again
    assert pipeline.reparse_mapstats(db, "overview") == (1, 0)                 # from the archive, no network
    assert db.frame("SELECT count(*) AS n FROM map_rounds")["n"][0] == 24
    assert nuke.mapstats_id not in [t[1] for t in db.mapstats_todo("overview")]
    assert db.frame("SELECT parser_version FROM mapstats_pages")["parser_version"].tolist() == [3]


def _set_nuke_score(db, m, score1, score2):
    with db.con, db.con.cursor() as cur:
        mapid = db._map_id(cur, "Nuke")
        for team, score in ((m.team1.team_id, score1), (m.team2.team_id, score2)):
            cur.execute("UPDATE matches SET score = %s WHERE matchid = %s AND mapid = %s AND sideid = 0 AND teamid = %s",
                        (score, m.match_id, mapid, team))


def test_round_history_that_does_not_match_the_score_is_not_stored(db):
    from conftest import FakeFetcher

    from hltv_scraper import pipeline

    m, nuke = _k27(db)
    _set_nuke_score(db, m, 13, 11)                                     # page: K27 11-13 Metizport
    url = pipeline.HLTV + nuke.mapstats_url
    assert pipeline.scrape_mapstats(db, lambda: FakeFetcher({url: load(OVERVIEW)}), "overview", give_up_after=99)[0] == 0
    assert db.frame("SELECT count(*) AS n FROM map_rounds")["n"][0] == 0
    assert "does not match the map score" in db.frame("SELECT last_error FROM mapstats_page_status WHERE mapstatsid = %(s)s",
                                                      {"s": nuke.mapstats_id})["last_error"][0]


def test_only_overtime_maps_are_read_again_for_overview_parser_2(db):
    """Parser 2 changed nothing on regulation maps: those pages are marked current without a new
    read, while a map that went to overtime is due again (its page is no longer archived)."""
    from conftest import FakeFetcher

    from hltv_scraper import pipeline

    m, nuke = _k27(db)
    url = pipeline.HLTV + nuke.mapstats_url
    pipeline.scrape_mapstats(db, lambda: FakeFetcher({url: load(OVERVIEW)}), "overview", give_up_after=99)
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE mapstats_pages SET parser_version = 1, html_gz = NULL")   # read by parser 1, page dropped
    assert db.stamp_regulation_overview() == 1                                     # 11-13: regulation
    assert nuke.mapstats_id not in [t[1] for t in db.mapstats_todo("overview")]
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE mapstats_pages SET parser_version = 1")
    _set_nuke_score(db, m, 14, 16)                                                 # overtime
    assert db.stamp_regulation_overview() == 0
    assert nuke.mapstats_id in [t[1] for t in db.mapstats_todo("overview")]
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE mapstats_pages SET parser_version = 1")
    _set_nuke_score(db, m, 11, 13)                                                 # a scan marks it before reading
    assert pipeline.scrape_mapstats(db, lambda: FakeFetcher({}), "overview", give_up_after=99) == (0, 0)
    assert nuke.mapstats_id not in [t[1] for t in db.mapstats_todo("overview")]


def test_health_check_counts_rounds_that_do_not_add_up(db):
    from conftest import FakeFetcher

    from hltv_scraper import pipeline
    from hltv_scraper.validate import health_check

    m, nuke = _k27(db)
    url = pipeline.HLTV + nuke.mapstats_url
    pipeline.scrape_mapstats(db, lambda: FakeFetcher({url: load(OVERVIEW)}), "overview", give_up_after=99)
    counts = lambda: {r["check"]: r["count"] for r in health_check(db)}
    assert counts()["rounds_not_matching_score"] == 0 and counts()["overtime_without_rounds"] == 0
    _set_nuke_score(db, m, 14, 16)                                     # the match page now says overtime
    assert counts()["rounds_not_matching_score"] == 1
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM map_rounds")
    assert counts()["overtime_without_rounds"] == 1


def test_each_parallel_fetcher_stays_on_its_own_thread():
    """A Playwright browser only works on the thread that started it."""
    import threading

    from hltv_scraper.pipeline import _FetcherPool

    class ThreadBound:
        def __enter__(self):
            self.thread = threading.get_ident()
            return self

        def __exit__(self, *exc):
            assert threading.get_ident() == self.thread

        def get(self, url, wait_for=None):
            if threading.get_ident() != self.thread:
                raise RuntimeError("Cannot switch to a different thread")
            return url

    with _FetcherPool(ThreadBound, 3) as pool:
        for _ in range(20):
            urls = [f"u{i}" for i in range(3)]
            assert pool.get_all(urls, "x") == urls
        assert pool.get_all(["a", "b"], "x") == ["a", "b"]          # a short last batch


def test_pages_marked_current_elsewhere_are_not_counted_as_failing(db):
    """2026-10-28: the archive import marked 486 pages as read without clearing their failure rows,
    so the coverage line kept counting them as failing for days."""
    from conftest import FakeFetcher

    from hltv_scraper import pipeline

    m, nuke = _k27(db)
    url = pipeline.HLTV + nuke.mapstats_url
    pipeline.scrape_mapstats(db, lambda: FakeFetcher({url: load(OVERVIEW)}), "overview", give_up_after=99)
    db.mark_mapstats_failed(nuke.mapstats_id, "overview", "browser crashed")      # left over from an earlier read
    failing = {r[0] for r in db.frame("SELECT mapstatsid FROM mapstats_page_status").values}
    assert nuke.mapstats_id in failing and len(failing) == 3                       # + Mirage, Cache (never read)
    pipeline.scrape_mapstats(db, lambda: FakeFetcher({}), "overview", give_up_after=99)
    left = {r[0] for r in db.frame("SELECT mapstatsid FROM mapstats_page_status").values}
    assert nuke.mapstats_id not in left and len(left) == 2                         # the unread ones still count


def test_stats_only_map_retains_stats_and_completion_marker(db, monkeypatch):
    from conftest import FakeFetcher
    from hltv_scraper import pipeline

    monkeypatch.setenv("HLTV_MAP_STATS_ONLY", "1")
    _, nuke = _k27(db)
    url = pipeline.HLTV + nuke.mapstats_url
    pipeline.scrape_mapstats(db, lambda: FakeFetcher({url: load(OVERVIEW)}), "overview", give_up_after=99)
    assert db.frame("SELECT count(*) AS n FROM map_headshots")["n"][0] == 10
    assert db.frame("SELECT html_gz IS NULL AS compact FROM mapstats_pages")["compact"].tolist() == [True]
    assert nuke.mapstats_id not in [t[1] for t in db.mapstats_todo("overview")]
