"""Integration tests against a real PostgreSQL (set HLTV_TEST_DSN)."""

from dataclasses import replace
from datetime import date

from conftest import load
from hltv_scraper.analysis import fantasy_sheets, player_performance, write_workbook
from hltv_scraper.models import MapScore, RankedTeam
from hltv_scraper.parsers import parse_fantasy, parse_match, parse_rankings

DAY = date(2026, 6, 20)


def seeded(db):
    db.save_rankings(parse_rankings(load("rankings.html")), on=date(2026, 6, 10))
    match = parse_match(load("match_tyloo_9z.html"), 2394892)
    db.save_match(match)
    return match


def count(db, table):
    return db.frame(f"SELECT count(*) AS n FROM {table}")["n"][0]


def test_rankings_resolve_missing_ids_by_name(db):
    teams = parse_rankings(load("rankings.html"))
    db.save_rankings(teams, on=date(2026, 6, 1))
    assert count(db, "team_rankings") == 3  # TYLOO has no id and is unknown yet
    seeded(db)  # the match page teaches us TYLOO's id
    db.save_rankings(teams, on=date(2026, 6, 11))
    latest = db.latest_ranking()
    assert latest["name"].tolist() == ["Vitality", "Spirit", "9z", "TYLOO"]
    assert db.latest_ranking(top=2)["teamid"].tolist() == [9565, 7020]


def test_save_match_is_idempotent(db):
    match = seeded(db)
    counts = {t: count(db, t) for t in ("match_overview", "matches", "player_stats", "players")}
    assert counts == {"match_overview": 1, "matches": 14, "player_stats": 90, "players": 10}
    db.save_match(match)
    assert {t: count(db, t) for t in counts} == counts
    assert db.known_match_ids() == {2394892}


def test_new_maps_are_registered(db):
    match = seeded(db)
    extra = replace(match, match_id=1, scores=[MapScore(4863, "Brand New", "total", 13)], player_stats=[], players={})
    db.save_match(extra)
    assert "Brand New" in db.table("maps")["name"].tolist()


def test_queries(db):
    seeded(db)
    wr = db.query("winrate", teamid=9996, mapid=None, opponentid=None, start_date=DAY)
    assert dict(zip(wr["map"], wr["win_prct"])) == {"All": 100, "Overpass": 100, "Inferno": 100}
    wr = db.query("winrate", teamid=4863, mapid=0, opponentid=9996, start_date=DAY)
    assert (wr["n_wins"][0], wr["n_games"][0]) == (0, 1)
    assert db.query("winrate", teamid=4863, mapid=0, opponentid=None, start_date=date(2027, 1, 1)).empty

    hist = db.query("match_history", teamid=4863, mapid=0, sideid=0, start_date=DAY)
    assert hist[["team", "score", "opponent", "score_opponent", "event"]].values.tolist() == [
        ["TYLOO", 0, "9z", 2, "IEM Cologne Major 2026 Stage 2"]
    ]
    rating = db.query("player_rating", playerid=19645, mapid=0, sideid=0, start_date=DAY)
    assert float(rating["avg_rating"][0]) == 1.06

    perf = player_performance(db, min_maps=1, start_date=DAY)
    assert len(perf) == 10 and perf["maps_played"].eq(2).all()
    assert perf["score_performance"].between(0, 1).all()
    assert perf.set_index("player").loc["JamYoung", "team"] == "TYLOO"
    only_9z = player_performance(db, min_maps=1, team_ids=[9996], start_date=DAY)
    assert set(only_9z["team"]) == {"9z"}


def test_fantasy_import_and_spreadsheet(db, tmp_path, monkeypatch):
    seeded(db)
    picks = parse_fantasy(load("fantasy.html"))
    skipped = db.save_fantasy(picks)
    assert [p.team for p in skipped] == ["Unknown Five"]
    assert count(db, "fantasies") == 3

    ratings = db.query("fantasy_ratings", fantasyid=612, vs=None, event_only=False, win=None, start_date=DAY)
    by_player = ratings.set_index("playerid")
    assert float(by_player.loc[19645, "avg_rating"]) == 1.06 and by_player.loc[19645, "n_games"] == 1
    won = db.query("fantasy_ratings", fantasyid=612, vs=None, event_only=True, win=True, start_date=DAY)
    assert won.set_index("playerid").loc[19645, "n_games"] == 0  # TYLOO lost
    assert won.set_index("playerid").loc[12092, "n_games"] == 1  # 9z won

    monkeypatch.setattr("hltv_scraper.db.date", type("D", (), {"today": staticmethod(lambda: DAY)}))
    sheets = fantasy_sheets(db, 612)
    overview = sheets["Overview"].set_index("player")
    assert overview.loc["JamYoung", "avg_points"] == (1.06 - 1) * 50
    assert sheets["Head to Head Teams"].set_index("Team \\ Opponent").loc["9z", "TYLOO"] == "100.0 (1)"
    path = write_workbook(sheets, tmp_path / "out.xlsx")
    assert path.stat().st_size > 0
