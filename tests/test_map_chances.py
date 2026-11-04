"""HLTV's veto simulation ("Map chances") on upcoming match pages."""

from datetime import datetime, timedelta, timezone

import pytest

from conftest import FakeFetcher, load
from hltv_scraper import pipeline
from hltv_scraper.models import UpcomingMatch
from hltv_scraper.parsers import MapChancesParseError, parse_map_chances

GENONE = "https://www.hltv.org/matches/2400124/genone-vs-maybe-cct-2026-europe-series-13"


def test_map_chances_genone_maybe():
    found = parse_map_chances(load("match_upcoming_genone_maybe.html"), 2400124)
    assert found.match_id == 2400124
    # as listed on the page, likeliest first; map names as stored everywhere else ("Dust 2")
    assert found.chances == (("Ancient", 68), ("Dust 2", 68), ("Anubis", 56), ("Cache", 51),
                             ("Nuke", 50), ("Inferno", 7), ("Mirage", 1))
    assert [v.rank for v in found.vetoes] == [1, 2, 3]
    best = found.vetoes[0]
    assert best.maps == ("Dust 2", "Ancient", "Anubis") and best.chance == 16
    assert [(s.step, s.team, s.action, s.map, s.chance) for s in best.steps] == [
        (1, "GenOne", "removed", "Mirage", 56), (2, "MAYBE", "removed", "Inferno", 52),
        (3, "GenOne", "picked", "Dust 2", 30), (4, "MAYBE", "picked", "Ancient", 26),
        (5, "GenOne", "removed", "Nuke", 17), (6, "MAYBE", "removed", "Cache", 12),
        (7, None, "leftover", "Anubis", 31)]
    assert found.vetoes[1].maps == ("Dust 2", "Ancient", "Nuke") and found.vetoes[1].chance == 12
    assert found.vetoes[2].steps[0].team == "MAYBE"  # the 3rd likeliest has MAYBE starting


@pytest.mark.parametrize("fixture", ["match_upcoming_tbd.html", "match_tyloo_9z.html", "match_k27_metizport.html"])
def test_no_simulation_on_tbd_or_finished_pages(fixture):
    assert parse_map_chances(load(fixture), 1) is None


def test_changed_layout_is_an_error_not_silence():
    html = load("match_upcoming_genone_maybe.html")
    with pytest.raises(MapChancesParseError):  # percentages gone
        parse_map_chances(html.replace('class="simulated-veto-step-chance">68%', 'class="simulated-veto-step-chance">high'), 1)
    with pytest.raises(MapChancesParseError):  # map list emptied
        parse_map_chances(html.replace("simulated-veto-chances-list", "something-else"), 1)
    with pytest.raises(MapChancesParseError):  # a veto line it cannot read
        parse_map_chances(html.replace("removes Mirage", "bans Mirage", 1), 1)
    with pytest.raises(MapChancesParseError):  # maps line disagrees with the picks
        parse_map_chances(html.replace("Dust2, Ancient and Anubis played", "Nuke, Ancient and Anubis played"), 1)


def _upcoming(match_id, hours, team1="GenOne", team2="MAYBE", live=False, title="", url=GENONE):
    return UpcomingMatch(match_id, datetime.now(timezone.utc) + timedelta(hours=hours), team1, team2,
                         "CCT", "bo3", 0, live, url, title)


def test_todo_only_known_teams_soon_and_not_recently_read(db):
    db.save_upcoming([
        _upcoming(1, 3), _upcoming(2, 30, url="u2"), _upcoming(3, 100, url="u3"),     # 3: too far ahead
        _upcoming(4, 2, team2="TBD", url="u4"), _upcoming(5, 1, live=True, url="u5"),
        _upcoming(6, 5, title="Grand final", url="u6"), _upcoming(7, -1, url="u7"),   # 7: started
    ])
    assert db.map_chances_todo() == [(1, GENONE), (2, "u2")]
    db.mark_map_chances(1)
    db.mark_map_chances(2)
    assert db.map_chances_todo() == []        # both just read
    with db.con, db.con.cursor() as cur:      # an hour later: the soon one is due again, the later one not
        cur.execute("UPDATE map_chances_status SET checked_at = now() - interval '1 hour'")
    assert db.map_chances_todo() == [(1, GENONE)]


def test_scan_step_stores_chances_history_and_vetoes(db):
    db.save_upcoming([_upcoming(2400124, 3), _upcoming(2, 4, url="u-tbd"), _upcoming(3, 5, url="u-broken")])
    pages = {GENONE: load("match_upcoming_genone_maybe.html"), "u-tbd": load("match_upcoming_tbd.html")}
    stored, missing, failed = pipeline.scrape_map_chances(db, lambda: FakeFetcher(pages))
    assert (stored, missing, failed) == (1, 1, 1)
    chances = db.frame("SELECT map, chance FROM map_chances WHERE matchid = 2400124 ORDER BY position")
    assert list(chances.itertuples(index=False, name=None))[:3] == [("Ancient", 68), ("Dust 2", 68), ("Anubis", 56)]
    vetoes = db.frame("SELECT rank, maps, chance FROM simulated_vetoes ORDER BY rank")
    assert vetoes["maps"][0] == ["Dust 2", "Ancient", "Anubis"] and list(vetoes["chance"]) == [16, 12, 11]
    assert len(db.frame("SELECT * FROM simulated_veto_steps")) == 21
    status = db.frame("SELECT matchid, found, last_error IS NOT NULL AS failed FROM map_chances_status ORDER BY matchid")
    assert list(status.itertuples(index=False, name=None)) == [(2, False, False), (3, False, True), (2400124, True, False)]
    assert db.map_chances_coverage() == {"upcoming_48h": 3, "with_map_chances": 1, "pages_failing": 1}

    # HLTV moves its projection: the current rows follow, the history keeps both values
    moved = load("match_upcoming_genone_maybe.html").replace(
        '<span>Ancient</span><span class="simulated-veto-step-chance">68%', '<span>Ancient</span><span class="simulated-veto-step-chance">56%')
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE map_chances_status SET checked_at = now() - interval '2 hours'")
        cur.execute("UPDATE map_chances_history SET seen_at = seen_at - interval '2 hours'")
    pipeline.scrape_map_chances(db, lambda: FakeFetcher({GENONE: moved, "u-tbd": pages["u-tbd"]}))
    assert db.frame("SELECT chance FROM map_chances WHERE matchid = 2400124 AND map = 'Ancient'")["chance"][0] == 56
    history = db.frame("SELECT chance FROM map_chances_history WHERE matchid = 2400124 AND map = 'Ancient' ORDER BY seen_at")
    assert list(history["chance"]) == [68, 56]
    assert len(db.frame("SELECT * FROM map_chances_history WHERE matchid = 2400124")) == 8  # 7 maps + 1 move

    # a later read without the box (match about to go live) keeps the last projection
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE map_chances_status SET checked_at = now() - interval '2 hours'")
    pipeline.scrape_map_chances(db, lambda: FakeFetcher({GENONE: pages["u-tbd"], "u-tbd": pages["u-tbd"]}))
    assert len(db.frame("SELECT * FROM map_chances WHERE matchid = 2400124")) == 7


def test_scan_step_stops_after_failures_in_a_row(db):
    db.save_upcoming([_upcoming(i, i, url=f"u{i}") for i in range(1, 7)])
    fetcher = FakeFetcher({})
    assert pipeline.scrape_map_chances(db, lambda: fetcher) == (0, 0, 3)
    assert fetcher.requested == ["u1", "u2", "u3"]


def test_health_checks_flag_unreadable_and_gone(db):
    from hltv_scraper.validate import health_check

    db.save_upcoming([_upcoming(i, 2, url=f"u{i}") for i in range(1, 7)])
    for i in range(1, 7):
        db.mark_map_chances(i)
    db.mark_map_chances(9, "MapChancesParseError: the Map chances list is empty")
    checks = {c["check"]: c["count"] for c in health_check(db)}
    assert checks["map_chances_gone"] == 1 and checks["map_chances_unreadable"] == 1
    from hltv_scraper.parsers import parse_map_chances as parse
    db.save_map_chances(parse(load("match_upcoming_genone_maybe.html"), 1))
    checks = {c["check"]: c["count"] for c in health_check(db)}
    assert checks["map_chances_gone"] == 0
