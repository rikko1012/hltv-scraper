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
