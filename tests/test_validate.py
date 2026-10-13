"""Validation rules, including the real cases from the first full backfill (alert #2)."""

from dataclasses import replace

from conftest import load
from hltv_scraper.models import MapScore
from hltv_scraper.parsers import parse_match
from hltv_scraper.validate import ERROR, WARN, validate_match

HTML = load("match_tyloo_9z.html")
BASE = parse_match(HTML, 2394892)          # TYLOO 0-2 9z, maps Overpass + Inferno
NINE_Z = 9996


def codes(match):
    return {(i.severity, i.code) for i in validate_match(match)}


def with_series(match, t1, t2):
    scores = [s for s in match.scores if s.map != "All"]
    return replace(match, scores=scores + [MapScore(4863, "All", "total", t1), MapScore(NINE_Z, "All", "total", t2)])


def test_real_page_is_clean():
    assert validate_match(BASE) == []


def test_forfeited_map_explains_series_score():
    # like HLTV 2397324 (K27 2-0 Nemiga: map 1 "Default", only Mirage played)
    series_3_0 = with_series(BASE, 0, 3)
    assert (WARN, "series_mismatch") in codes(series_3_0)
    assert codes(replace(series_3_0, forfeited_maps=1)) == set()
    # TYLOO won the forfeited map: 1-2 adds up
    assert codes(replace(with_series(BASE, 1, 2), forfeited_maps=1)) == set()
    # ...but not without a forfeit, and not two missing maps for one forfeit
    assert (WARN, "series_mismatch") in codes(with_series(BASE, 1, 2))
    assert (WARN, "series_mismatch") in codes(replace(with_series(BASE, 0, 4), forfeited_maps=1))


def test_parser_counts_default_maps():
    default_map = ('<div class="mapholder"><div class="played"><div class="mapname">Default</div></div>'
                   '<div class="results"><div class="results-center-half-score"></div></div></div>')
    html = HTML.replace('<div class="mapholder">', default_map + '<div class="mapholder">', 1)
    match = parse_match(html, 1)
    assert match.forfeited_maps == 1
    assert {s.map for s in match.scores} == {"All", "Overpass", "Inferno"}  # no row for the forfeit


def test_half_ratings_above_5_are_fine_whole_map_warns_impossible_errors():
    def rated(side, value):
        stats = [replace(s, rating=value) if (s.player_id, s.map, s.side) == (19645, "Overpass", side) else s
                 for s in BASE.player_stats]
        return replace(BASE, player_stats=stats)

    assert codes(rated("t", 5.21)) == set()                      # like HLTV 2397769 Mirage/t
    assert codes(rated("ct", 10.29)) == set()                    # HLTV 2387371 Mirage/ct: a one-round half
    assert codes(rated("total", 5.5)) == {(WARN, "unusual_stat")}
    assert (ERROR, "stat_out_of_range") in codes(rated("t", 21.0))
    assert (ERROR, "stat_out_of_range") in codes(rated("total", -0.1))


def test_substitute_in_series_totals_is_fine_but_not_per_map():
    sub = next(s for s in BASE.player_stats if s.team_id == NINE_Z and s.map == "All")
    in_totals = [replace(sub, player_id=1, side=side) for side in ("total", "ct", "t")]
    assert codes(replace(BASE, player_stats=BASE.player_stats + in_totals)) == set()
    on_map = [replace(sub, player_id=1, map="Overpass")]
    assert (WARN, "player_count") in codes(replace(BASE, player_stats=BASE.player_stats + on_map))


def test_half_round_swing_is_fine():
    # like HLTV 2396662 (Dust 2/t +56.1 %), 2396594 (Nuke/t +51.81 %) and 2368862 (Mirage/t +112.25 %
    # on a one-round half: 4 kills, 0 deaths)
    def swing(side, value):
        stats = [replace(s, round_swing=value) if (s.player_id, s.map, s.side) == (19645, "Overpass", side) else s
                 for s in BASE.player_stats]
        return replace(BASE, player_stats=stats)

    assert codes(swing("t", 56.1)) == set()
    assert codes(swing("t", 112.25)) == set()
    assert codes(swing("total", 45.0)) == {(WARN, "unusual_stat")}
    assert (ERROR, "stat_out_of_range") in codes(swing("t", 1200.0))
