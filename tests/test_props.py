"""PrizePicks / Underdog prop boards, from saved API responses (no network)."""

import json

import pytest

from conftest import FIXTURES
from hltv_scraper import cli
from hltv_scraper.props import BlockedError, market_of, parse_json, prizepicks, underdog
from hltv_scraper.props.board import compare, frame, select, stat_key

UD = json.loads((FIXTURES / "props" / "underdog.json").read_text())
PP = json.loads((FIXTURES / "props" / "prizepicks.json").read_text())


def by(props, player, stat=None):
    return [p for p in props if p.player == player and (stat is None or p.stat == stat)]


def test_underdog_lines_with_team_opponent_and_payouts():
    props = underdog.parse(UD)
    assert len(props) == len(UD["over_under_lines"])
    (zywoo,) = by(props, "ZywOo")
    assert (zywoo.sport, zywoo.stat, zywoo.line) == ("CS2", "Kills on Maps 1+2", 34.5)
    assert (zywoo.team, zywoo.opponent) == ("Team Vitality", "1w Team")
    assert (zywoo.higher, zywoo.lower, zywoo.odds_type) == (1.0, 1.0, "standard")
    assert zywoo.start_time.isoformat() == "2026-10-03T11:30:00+00:00"
    (xantares,) = by(props, "XANTARES")  # leading blank in the API name
    assert xantares.team
    (henry,) = by(props, "Derrick Henry")
    assert (henry.team, henry.opponent, henry.sport) == ("Baltimore Ravens", "Tennessee Titans", "NFL")
    (jeanty,) = by(props, "Ashton Jeanty")
    assert (jeanty.odds_type, jeanty.higher, jeanty.lower) == ("alt", 1.1, 0.85)
    (first_td,) = by(props, "Jonathan Taylor")
    assert first_td.lower is None and first_td.higher == 1.97
    zverev = by(props, "Alexander Zverev")
    assert zverev and all(p.opponent == "Juncheng Shang" and p.sport == "TENNIS" for p in zverev)
    (giannis,) = by(props, "Giannis Antetokounmpo")  # season-long prop: no game
    assert giannis.start_time is None and giannis.matchup == ""


def test_prizepicks_projections():
    props = prizepicks.parse(PP)
    assert len(props) == 6  # in-game and zero lines dropped
    kills = by(props, "ZywOo", "MAPS 1-2 Kills")
    assert {(p.line, p.odds_type) for p in kills} == {(36.5, "standard"), (31.5, "goblin")}
    goblin = next(p for p in kills if p.odds_type == "goblin")
    assert goblin.lower is None and goblin.higher == 1.0
    standard = next(p for p in kills if p.odds_type == "standard")
    assert (standard.sport, standard.team, standard.opponent) == ("CS2", "VIT", "1WIN")
    assert standard.start_time.isoformat() == "2026-10-03T07:30:00-04:00"
    (henry,) = [p for p in by(props, "Derrick Henry") if p.odds_type == "standard"]
    assert (henry.team, henry.opponent, henry.matchup) == ("BAL", "TEN", "TEN @ BAL")
    assert len(prizepicks.parse(PP, include_live=True)) == 7


def test_prizepicks_pages_are_merged():
    page2 = {"data": [PP["data"][0]], "included": PP["included"][:2]}
    merged = prizepicks.merge([PP, page2])
    assert len(merged["data"]) == len(PP["data"]) + 1
    assert len(merged["included"]) == len(PP["included"])
    assert prizepicks._next_page({"meta": {"total_pages": 3}, "data": [1]}, 1) == 2
    assert prizepicks._next_page({"meta": {"total_pages": 3}, "data": [1]}, 3) is None
    assert prizepicks._next_page({"links": {}, "data": [1]}, 1) is None


def test_prizepicks_league_ids():
    assert prizepicks.resolve_league("valorant") == "159"
    assert prizepicks.resolve_league("LoL") == "121"
    assert prizepicks.resolve_league("265") == "265"
    assert prizepicks.resolve_league(None) is None
    assert "league_id=174" in prizepicks.url("dota")
    with pytest.raises(ValueError, match="pass its number"):
        prizepicks.resolve_league("CS2")


def test_prizepicks_apify_rows():
    rows = [{"player_name": "ZywOo", "player_team": "VIT", "home_team": "1WIN", "away_team": "VIT",
             "line": 36.5, "stat": "MAPS 1-2 Kills", "league": "CS2", "odds_tier": "standard",
             "start_time": "2026-10-03T07:30:00-04:00", "projection_id": "1"},
            {"player_name": "donk", "line": 31.5, "stat": "MAPS 1-2 Kills", "league": "CS2", "odds_tier": "demon"}]
    a, b = prizepicks.parse_apify(rows)
    assert (a.opponent, a.matchup, a.sport, a.line) == ("1WIN", "VIT @ 1WIN", "CS2", 36.5)
    assert (b.odds_type, b.lower) == ("demon", None)


def test_apify_rows_without_league_are_kept(monkeypatch, capsys):
    rows = [{"player_name": "ZywOo", "player_team": "VIT", "home_team": "1WIN", "away_team": "VIT",
             "line": 36.5, "stat": "MAPS 1-2 Kills", "projection_id": "1"}]
    asked = []
    monkeypatch.setattr(prizepicks, "fetch_apify", lambda leagues, *a, **k: asked.append(leagues) or rows)
    assert cli.main(["props", "--book", "prizepicks", "--pp-method", "apify"]) == 0
    assert asked == [["CS2"]]
    assert "ZywOo" in capsys.readouterr().out


def test_challenge_page_is_reported_as_blocked():
    with pytest.raises(BlockedError, match="not JSON"):
        parse_json(b"<html><p>Please enable JS and disable any ad blocker</p></html>", "pp")


def test_stat_names_match_across_books():
    assert stat_key("Kills on Maps 1+2") == stat_key("MAPS 1-2 Kills")
    assert stat_key("Headshots on Maps 1+2") == stat_key("MAPS 1-2 Headshots")
    assert stat_key("Kills on Map 1") != stat_key("MAPS 1-2 Kills")
    assert stat_key("Rush Yards") == stat_key("Rushing Yards")


def test_compare_and_filters():
    props = underdog.parse(UD) + prizepicks.parse(PP)
    df = compare(props)
    rows = {(r.player, r.market, r.maps): r for r in df.itertuples()}
    zywoo = rows[("ZywOo", "kills", "1-2")]
    assert (zywoo.prizepicks, zywoo.underdog, zywoo.diff) == (36.5, 34.5, -2.0)
    assert (zywoo.team, zywoo.opponent) == ("Team Vitality", "1w Team")
    assert ("donk", "kills", "1-2") in rows
    assert df["diff"].abs().is_monotonic_decreasing

    esports = select(props, esports=True)
    assert esports and {p.sport for p in esports} <= {"CS2", "LOL"}
    assert {p.sport for p in select(props, ["cs"])} == {"CS2"}
    assert all(p.odds_type == "standard" for p in select(props, standard_only=True))
    assert list(frame(esports).columns)[:4] == ["book", "sport", "league", "player"]


def test_market_and_maps_from_stat():
    (zywoo,) = by(underdog.parse(UD), "ZywOo")
    assert (zywoo.market, zywoo.maps) == ("kills", "1-2")
    pp = prizepicks.parse(PP)
    assert {(p.market, p.maps) for p in by(pp, "ZywOo")} == {("kills", "1-2"), ("headshots", "1-2")}
    assert market_of("MAP 3 Headshots") == ("headshots", "3")
    assert market_of("Kills on Map 1") == ("kills", "1")


def test_props_command_is_cs2_kills_and_headshots(monkeypatch, tmp_path, capsys):
    asked = []
    monkeypatch.setattr(underdog, "fetch", lambda *a, sport=None, **k: asked.append(sport) or UD)
    monkeypatch.setattr(prizepicks, "fetch_http", lambda *a, **k: PP)
    assert cli.main(["props", "--dir", str(tmp_path), "--tz", "America/New_York"]) == 0
    assert asked == ["CS2"]  # Underdog is asked for CS only
    assert {f.name for f in tmp_path.iterdir()} == {"prizepicks.csv", "underdog.csv", "compare.csv"}
    compared = (tmp_path / "compare.csv").read_text()
    assert "ZywOo,Team Vitality,1w Team,kills,1-2,36.5,34.5,-2.0" in compared
    assert "2026-10-03 07:30" in (tmp_path / "prizepicks.csv").read_text()
    for name in ("prizepicks.csv", "underdog.csv"):
        text = (tmp_path / name).read_text()
        assert "Derrick Henry" not in text and "Clear" not in text  # NFL, LoL dropped

    capsys.readouterr()
    assert cli.main(["props", "--book", "prizepicks", "--market", "headshots"]) == 0
    out = capsys.readouterr().out
    assert "MAPS 1-2 Headshots" in out and "MAPS 1-2 Kills" not in out


def test_props_command_keeps_only_maps_1_2(monkeypatch, capsys):
    map3 = json.loads(json.dumps(PP))
    map3["data"][1]["attributes"]["stat_display_name"] = "MAP 3 Headshots"
    monkeypatch.setattr(prizepicks, "fetch_http", lambda *a, **k: map3)
    assert cli.main(["props", "--book", "prizepicks"]) == 0
    out = capsys.readouterr().out
    assert "MAPS 1-2 Kills" in out and "MAP 3" not in out
    assert cli.main(["props", "--book", "prizepicks", "--maps", "all"]) == 0
    assert "MAP 3 Headshots" in capsys.readouterr().out


def test_props_command_keeps_going_when_one_book_is_blocked(monkeypatch, tmp_path):
    def blocked(*a, **k):
        raise BlockedError("HTTP 403")

    monkeypatch.setattr(underdog, "fetch", lambda *a, **k: UD)
    monkeypatch.setattr(prizepicks, "fetch_http", blocked)
    out = tmp_path / "all.csv"
    assert cli.main(["props", "--pp-method", "http", "-o", str(out)]) == 0
    assert "underdog" in out.read_text() and "prizepicks" not in out.read_text()
    assert cli.main(["props", "--book", "prizepicks", "--pp-method", "http"]) == 1


def test_prizepicks_learns_league_ids(monkeypatch, tmp_path):
    monkeypatch.setattr(prizepicks, "LEAGUE_CACHE", tmp_path / "leagues.json")
    with pytest.raises(ValueError):
        prizepicks.resolve_league("CS2")
    prizepicks.learn_leagues(PP)
    assert prizepicks.resolve_league("CS2") == "265"
    assert "league_id=265" in prizepicks.url("cs2")
