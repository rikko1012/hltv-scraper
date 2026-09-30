from datetime import datetime, timezone

from conftest import load
from hltv_scraper.parsers import parse_upcoming


def test_upcoming_classic_layout():
    matches = parse_upcoming(load("upcoming_old.html"))
    assert [m.match_id for m in matches] == [2398900, 2398901, 2398902]  # live first, then by time
    live, mouz, final = matches
    assert live.live and (live.team1, live.team2, live.stars, live.format) == ("Spirit", "Vitality", 2, "bo3")
    assert mouz.time == datetime.fromtimestamp(1790852400, tz=timezone.utc)
    assert (mouz.team1, mouz.team2, mouz.event, mouz.stars) == ("MOUZ", "Falcons", "BLAST Premier Fall Final 2026", 1)
    assert final.title == "Grand final" and final.format == "bo5"


def test_upcoming_wrapper_layout():
    matches = parse_upcoming(load("upcoming_new.html"))
    assert [m.match_id for m in matches] == [2398911, 2398910]
    legacy = matches[1]
    assert (legacy.team1, legacy.team2, legacy.event, legacy.stars, legacy.format) == (
        "Legacy", "TYLOO", "Esports World Cup 2026", 1, "bo3")
    # teams missing from the markup fall back to the URL slug
    assert (matches[0].team1, matches[0].team2, matches[0].event) == ("aurora", "3dmax", "CCT Europe Series 12")


def test_upcoming_real_page():
    matches = {m.match_id: m for m in parse_upcoming(load("upcoming_real.html"))}
    assert len(matches) == 207
    # the star rating has a "matchLive" class on every match - only live="true" counts
    assert [m.match_id for m in matches.values() if m.live] == [2398549]
    b8 = matches[2397938]
    assert (b8.team1, b8.team2, b8.event, b8.format, b8.stars, b8.live) == (
        "B8", "Luminosity", "Stake Ranked Episode 4", "bo3", 1, False)
    assert b8.time == datetime(2026, 10, 1, 10, 0, tzinfo=timezone.utc)
    assert matches[2398757].stars == 5 and matches[2398757].format == "bo5"
