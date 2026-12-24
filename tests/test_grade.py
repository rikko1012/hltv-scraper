"""Grading PrizePicks and Underdog CS2 lines against HLTV stats."""

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd

from hltv_scraper.props.grade import grade, map_numbers, opponent_fits, same_team, summary

NY = ZoneInfo("America/New_York")
NOW = datetime(2026, 10, 5, 12, tzinfo=timezone.utc)


def prop(line_id, player, market, line, start="2026-10-03 07:30", seen="2026-10-03 10:00", **kw):
    return {"line_id": line_id, "player": player, "team": kw.get("team", "Team Vitality"),
            "opponent": kw.get("opponent", "1w Team"), "market": market, "maps": kw.get("maps", "1-2"),
            "line": line, "start_time": start, "seen_at": seen, "stat": f"{market} on Maps 1+2"}


def stat(matchid, number, player, k, hs, team="Vitality", opponent="1win", day=date(2026, 10, 3), k_page=None):
    return {"matchid": matchid, "date": day, "number": number, "playerid": hash(player) % 1000, "player": player,
            "team": team, "opponent": opponent, "k_page": k if k_page is None else k_page, "k_stats": k, "hs": hs}


STATS = pd.DataFrame([
    stat(1, 1, "ZywOo", 20, 9), stat(1, 2, "ZywOo", 18, 8), stat(1, 3, "ZywOo", 25, 11),
    stat(1, 1, "apEX", 10, 5), stat(1, 2, "apEX", 12, 6),
    stat(1, 1, "flameZ", 14, None), stat(1, 2, "flameZ", 15, None),  # map-stats pages not scraped yet
    stat(1, 1, "mezii", 11, 4),  # stand-in on map 2 played by someone else
    stat(2, 1, "donk", 30, 12, team="Spirit", opponent="ShindeN"),  # Bo1
])


def test_grades_kills_and_headshots_on_maps_1_2():
    history = pd.DataFrame([prop("a", "ZywOo", "kills", 37.5), prop("b", "ZywOo", "headshots", 17.5),
                            prop("c", "apEX", "kills", 22.0)])
    g = grade(history, STATS, now=NOW, tz=NY).set_index("line_id")
    assert g.loc["a", ["status", "result", "actual", "map_values"]].tolist() == ["graded", "higher", 38, "20+18"]
    assert g.loc["b", ["status", "result", "actual"]].tolist() == ["graded", "lower", 17]  # map 3 not counted
    assert g.loc["c", ["result", "actual"]].tolist() == ["push", 22]
    assert summary(g.reset_index()).startswith("3 graded, 0 void, 0 pending, 0 no_match, higher hit 1/3")


def test_void_pending_and_no_match():
    history = pd.DataFrame([
        prop("bo1", "donk", "kills", 30.5, team="Team Spirit", opponent="ShindeN"),
        prop("standin", "mezii", "kills", 20.5),
        prop("hs_todo", "flameZ", "headshots", 12.5),
        prop("kills_ok", "flameZ", "kills", 25.5),
        prop("later", "ropz", "kills", 30.5, start="2026-10-05 07:00"),
        prop("gone", "nobody", "kills", 30.5, start="2026-09-28 07:00"),
    ])
    g = grade(history, STATS, now=NOW, tz=NY).set_index("line_id")
    assert g.loc["bo1", ["status", "note"]].tolist() == ["void", "only 1 map(s) played"]
    assert g.loc["standin", ["status", "note"]].tolist() == ["void", "did not play map 2"]
    assert g.loc["hs_todo", ["status", "note"]].tolist() == ["pending", "headshots for map 1 not scraped yet"]
    assert g.loc["kills_ok", ["status", "actual"]].tolist() == ["graded", 29]
    assert g.loc["later", "status"] == "pending"
    assert g.loc["gone", "status"] == "no_match"


def test_maps_1_3_and_bo1_map_1():
    # Maps 1-3 settles on the maps played (match 3 is a 2-0 for apEX's side); BO1 lines are "Map 1"
    stats = pd.concat([STATS, pd.DataFrame([stat(3, 1, "ropz", 21, 7), stat(3, 2, "ropz", 19, 9)])])
    history = pd.DataFrame([
        prop("m13_three", "ZywOo", "kills", 60.5, maps="1-3"),
        prop("m13_two", "ropz", "kills", 39.5, maps="1-3"),
        prop("m13_hs", "ropz", "headshots", 15.5, maps="1-3"),
        prop("bo1", "donk", "kills", 28.5, maps="1", team="Team Spirit", opponent="ShindeN"),
        prop("map3_unplayed", "ropz", "kills", 18.5, maps="3"),
    ])
    g = grade(history, stats, now=NOW, tz=NY).set_index("line_id")
    assert g.loc["m13_three", ["status", "actual", "map_values", "result"]].tolist() == ["graded", 63, "20+18+25", "higher"]
    assert g.loc["m13_two", ["status", "actual", "map_values", "result"]].tolist() == ["graded", 40, "21+19", "higher"]
    assert g.loc["m13_hs", ["status", "actual", "result"]].tolist() == ["graded", 16, "higher"]
    assert g.loc["bo1", ["status", "actual", "result"]].tolist() == ["graded", 30, "higher"]
    assert g.loc["map3_unplayed", ["status", "note"]].tolist() == ["void", "only 2 map(s) played"]


def test_closing_line_is_the_last_seen_before_start():
    history = pd.DataFrame([
        prop("a", "ZywOo", "kills", 35.5, seen="2026-10-02 20:00"),
        prop("a", "ZywOo", "kills", 38.5, seen="2026-10-03 11:00"),  # 07:00 New York
        prop("a", "ZywOo", "kills", 40.5, seen="2026-10-03 12:00"),  # after the 07:30 start: live line
    ])
    (row,) = grade(history, STATS, now=NOW, tz=NY).itertuples()
    assert (row.line, row.seen_at, row.result) == (38.5, "2026-10-03 11:00", "lower")


def test_a_line_moved_under_a_new_id_is_graded_once_at_its_closing_number():
    # Underdog re-posts a moved line under a new line_id, sometimes with skewed payouts ("alt")
    # or with the start pushed back a few minutes: still one prop, graded at its closing line
    def line(line_id, value, seen, book="underdog", odds_type="standard", start="2026-10-03 07:30"):
        return {**prop(line_id, "ZywOo", "kills", value, seen=seen, start=start), "book": book, "odds_type": odds_type}

    history = pd.DataFrame([
        line("first", 36.5, "2026-10-02 20:00"),
        line("skewed", 37.5, "2026-10-03 06:00", odds_type="alt"),
        line("moved", 38.5, "2026-10-03 09:00", start="2026-10-03 07:40"),
        line("pp", 37.5, "2026-10-02 20:00", book="prizepicks"),
        # PrizePicks goblins can be up several at once: each is its own line
        line("goblin_a", 35.5, "2026-10-02 20:00", book="prizepicks", odds_type="goblin"),
        line("goblin_b", 33.5, "2026-10-02 20:00", book="prizepicks", odds_type="goblin"),
    ])
    g = grade(history, STATS, now=NOW, tz=NY).set_index("line_id")
    assert sorted(g.index) == ["goblin_a", "goblin_b", "moved", "pp"]
    assert g.loc["moved", ["book", "line", "result"]].tolist() == ["underdog", 38.5, "lower"]
    assert g.loc["pp", ["book", "odds_type", "result"]].tolist() == ["prizepicks", "standard", "higher"]
    assert g.loc[["goblin_a", "goblin_b"], "result"].tolist() == ["higher", "higher"]


def test_lines_up_together_or_in_another_match_are_not_chained():
    def line(line_id, value, seen, start="2026-10-03 07:30", opponent="1w Team"):
        return {**prop(line_id, "ZywOo", "kills", value, seen=seen, start=start, opponent=opponent),
                "book": "underdog", "odds_type": "standard"}

    history = pd.DataFrame([
        line("a", 36.5, "2026-10-02 20:00"),
        line("b", 34.5, "2026-10-02 20:00"),                           # up in the same scrape as "a"
        line("other_day", 30.5, "2026-10-01 20:00", start="2026-10-02 07:30"),
        line("other_team", 31.5, "2026-10-02 21:00", opponent="Team Spirit"),
    ])
    g = grade(history, STATS, now=NOW, tz=NY).set_index("line_id")
    assert sorted(g.index) == ["a", "b", "other_day", "other_team"]


def test_same_nickname_in_two_matches_is_settled_by_team():
    stats = pd.concat([STATS, pd.DataFrame([stat(3, 1, "ZywOo", 1, 0, team="Other", opponent="X"),
                                            stat(3, 2, "ZywOo", 1, 0, team="Other", opponent="X")])])
    (row,) = grade(pd.DataFrame([prop("a", "ZywOo", "kills", 30.5)]), stats, now=NOW, tz=NY).itertuples()
    assert (row.matchid, row.actual) == (1, 38)


def test_two_players_with_one_name_in_a_match_never_stop_the_grading():
    # one "jason" on each team and lines naming no opponent: the team tells them apart, or the line waits
    stats = pd.concat([STATS, pd.DataFrame([
        stat(5, 1, "jason", 20, 9, team="Overtake", opponent="Reign"), stat(5, 2, "jason", 18, 8, team="Overtake", opponent="Reign"),
        stat(5, 1, "Jason", 5, 1, team="Reign", opponent="Overtake"), stat(5, 2, "Jason", 6, 2, team="Reign", opponent="Overtake"),
    ])])
    history = pd.DataFrame([prop("ot", "Jason", "kills", 30.5, team="Overtake", opponent=""),
                            prop("who", "Jason", "kills", 30.5, team="Somebody", opponent="")])
    g = grade(history, stats, now=NOW, tz=NY).set_index("line_id")
    assert g.loc["ot", ["status", "actual", "map_values"]].tolist() == ["graded", 38, "20+18"]
    assert g.loc["who", "status"] == "pending" and "two players named Jason" in g.loc["who", "note"]


def test_helpers():
    assert map_numbers("1-2") == [1, 2] and map_numbers("3") == [3] and map_numbers("") == []
    assert same_team("Team Vitality", "Vitality") and same_team("1w Team", "1win") is False
    assert same_team("Team Spirit", "Spirit") and not same_team("Team Liquid", "Team Spirit")


def test_grade_command_against_the_database(db, monkeypatch, tmp_path):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from test_db import seeded
    from hltv_scraper import cli

    match = seeded(db)  # TYLOO vs 9z on 2026-06-08: Map 1 Overpass, Map 2 Inferno
    mapids = {int(n): int(m) for n, m in db.frame(
        "SELECT number, mapid FROM match_maps WHERE matchid = %(m)s", {"m": match.match_id}).values}
    kills = {n: db.map_kills(match.match_id, mapids[n]) for n in (1, 2)}
    tyloo = set(db.frame("SELECT DISTINCT ps.playerid FROM player_stats ps JOIN teams t USING (teamid) "
                         "WHERE t.name = 'TYLOO'")["playerid"])
    player_id = next(p for p in kills[1] if p in tyloo)  # the line is TYLOO vs 9z
    name = db.frame("SELECT name FROM players WHERE playerid = %(p)s", {"p": player_id})["name"][0]
    db.save_headshots(match.match_id, 231120, [SimpleNamespace(player_id=p, k=k, hs=k // 2) for p, k in kills[1].items()])

    history = tmp_path / "history.csv"
    pd.DataFrame([
        prop("k", name.upper(), "kills", 0.5, start="2026-06-08 06:00", seen="2026-06-08 09:00", team="TYLOO", opponent="9z"),
        prop("hs", name, "headshots", 0.5, start="2026-06-08 06:00", seen="2026-06-08 09:00", team="TYLOO", opponent="9z"),
    ]).to_csv(history, index=False)
    monkeypatch.setattr(cli, "_db", lambda args: nullcontext(db))
    out = tmp_path / "graded.csv"
    assert cli.main(["grade", str(history), "-o", str(out)]) == 0

    g = pd.read_csv(out, dtype={"line_id": str}).set_index("line_id")
    assert g.loc["k", ["status", "result", "actual", "matchid"]].tolist() == [
        "graded", "higher", kills[1][player_id] + kills[2][player_id], match.match_id]
    # map 2's map-stats page is not stored yet: kills fall back to the match page, headshots wait
    assert g.loc["hs", ["status", "note"]].tolist() == ["pending", "headshots for map 2 not scraped yet"]


def test_never_settled_on_another_match_or_before_the_start():
    # Overtake Sector played Team X earlier the same day; the line is for tonight vs Reign Above
    stats = pd.concat([STATS, pd.DataFrame([stat(9, 1, "Jason", 12, 7, team="Overtake Sector", opponent="Team X"),
                                            stat(9, 2, "Jason", 10, 8, team="Overtake Sector", opponent="Team X")])])
    tonight = prop("t", "Jason", "kills", 29.5, team="Overtake Sector", opponent="Reign Above",
                   start="2026-10-03 21:00")
    g = grade(pd.DataFrame([tonight]), stats, now=datetime(2026, 10, 4, 3, tzinfo=timezone.utc), tz=NY)
    assert g.loc[0, "status"] == "pending" and "vs Team X only" in g.loc[0, "note"]
    g = grade(pd.DataFrame([tonight]), stats, now=datetime(2026, 10, 3, 20, tzinfo=timezone.utc), tz=NY)
    assert g.loc[0, ["status", "note"]].tolist() == ["pending", "not started yet"]
    g = grade(pd.DataFrame([tonight]), stats, now=NOW + pd.Timedelta(days=3), tz=NY)
    assert g.loc[0, "status"] == "no_match"


def test_opponent_spellings():
    assert opponent_fits("1w Team", "1win") and opponent_fits("ex-Keyd Stars", "Keyd Stars")
    assert opponent_fits("9z Team", "9z") and opponent_fits("Natus Vincere", "Natus Vincere")
    assert opponent_fits("FURIA Esports", "FURIA") and opponent_fits("MOUZ", "MOUZ NXT") is True
    assert not opponent_fits("Reign Above", "Team X") and not opponent_fits("Spirit", "Vitality")
    assert not opponent_fits("Metizport", "K27") and not opponent_fits(None, "Vitality")
    # abbreviations HLTV uses (seen on real lines, 2026-10-07)
    assert opponent_fits("Esport Academy Copenhagen", "EAC") and opponent_fits("Nice Try", "NT")
    assert opponent_fits("Rebels Gaming", "RBLS") and opponent_fits("Natus Vincere Junior", "NAVI Junior")
    assert not opponent_fits("Natus Vincere Junior", "Lazer Cats") and not opponent_fits("Bestia Academy", "Procyon")
    assert not opponent_fits("Nice Try", "INFINITE") and not opponent_fits("Esport Academy Copenhagen", "NT")


def test_closest_opponent_name_wins():
    stats = pd.concat([STATS, pd.DataFrame([
        stat(7, 1, "kyuubii", 20, 9, team="SAW", opponent="NAVI Junior"), stat(7, 2, "kyuubii", 18, 8, team="SAW", opponent="NAVI Junior"),
        stat(8, 1, "kyuubii", 5, 1, team="SAW", opponent="Natus Vincere Junior"), stat(8, 2, "kyuubii", 5, 1, team="SAW", opponent="Natus Vincere Junior"),
    ])])
    line = prop("a", "kyuubii", "kills", 30.5, team="SAW", opponent="Natus Vincere Junior")
    (row,) = grade(pd.DataFrame([line]), stats, now=NOW, tz=NY).itertuples()
    assert row.matchid == 8


def test_player_who_sat_out_is_void():
    # cej0t had lines for Fnatic vs Phantom but did not play: his teammates' match is on HLTV
    stats = pd.concat([STATS, pd.DataFrame([stat(5, n, p, 15, 6, team="Phantom", opponent="Fnatic")
                                            for p in ("a1", "a2") for n in (1, 2)])])
    line = prop("dnp", "cej0t", "kills", 26.5, team="Phantom", opponent="Fnatic")
    (row,) = grade(pd.DataFrame([line]), stats, now=NOW, tz=NY).itertuples()
    assert (row.status, row.matchid, row.note) == ("void", 5, "did not play (HLTV lineup: a1, a2)")


def test_player_under_another_spelling_is_graded():
    stats = pd.concat([STATS, pd.DataFrame([stat(6, n, "device", 20, 8, team="100 Thieves", opponent="JiJieHao")
                                            for n in (1, 2)])])
    line = prop("d", "dev1ce", "kills", 35.5, team="100 Thieves", opponent="JiJieHao")
    (row,) = grade(pd.DataFrame([line]), stats, now=NOW, tz=NY).itertuples()
    assert (row.status, row.actual, row.result) == ("graded", 40, "higher")


def test_prizepicks_lines_get_every_check():
    """PrizePicks lines go through the same checks as Underdog's: right opponent, not before the
    start, did-not-play, other spellings, HLTV's abbreviations, Map 1 / Map 2 / Maps 1-3."""
    def pp(line_id, player, market, line, **kw):
        return {**prop(line_id, player, market, line, **kw), "book": "prizepicks", "odds_type": kw.get("odds_type", "standard")}

    stats = pd.concat([STATS, pd.DataFrame(
        [stat(9, n, "Jason", 12, 7, team="Overtake Sector", opponent="Team X") for n in (1, 2)]          # earlier match
        + [stat(6, n, "device", 20, 8, team="100 Thieves", opponent="JiJieHao") for n in (1, 2)]         # spelt "dev1ce"
        + [stat(5, n, p, 15, 6, team="Phantom", opponent="Fnatic") for p in ("a1", "a2") for n in (1, 2)]  # cej0t sat out
        + [stat(7, n, "kyuubii", 20 + n, 9, team="SAW", opponent="NAVI Junior") for n in (1, 2, 3)]       # abbreviation
    )])
    history = pd.DataFrame([
        pp("wrong_match", "Jason", "kills", 29.5, team="Overtake Sector", opponent="Reign Above"),
        pp("not_started", "ZywOo", "kills", 30.5, start="2026-10-05 21:00"),
        pp("dnp", "cej0t", "kills", 26.5, team="Phantom", opponent="Fnatic"),
        pp("spelling", "dev1ce", "kills", 35.5, team="100 Thieves", opponent="JiJieHao"),
        pp("abbrev", "kyuubii", "kills", 40.5, team="SAW", opponent="Natus Vincere Junior"),
        pp("map1", "kyuubii", "kills", 20.5, team="SAW", opponent="Natus Vincere Junior", maps="1"),
        pp("map2", "kyuubii", "kills", 22.5, team="SAW", opponent="Natus Vincere Junior", maps="2"),
        pp("maps13", "kyuubii", "kills", 64.5, team="SAW", opponent="Natus Vincere Junior", maps="1-3"),
        pp("goblin", "ZywOo", "kills", 33.5, odds_type="goblin"),
    ])
    g = grade(history, stats, now=NOW, tz=NY).set_index("line_id")
    assert (g["book"] == "prizepicks").all()
    assert g.loc["wrong_match", "status"] == "no_match" and "vs Team X only" in g.loc["wrong_match", "note"]
    assert g.loc["not_started", ["status", "note"]].tolist() == ["pending", "not started yet"]
    assert g.loc["dnp", ["status", "note"]].tolist() == ["void", "did not play (HLTV lineup: a1, a2)"]
    assert g.loc["spelling", ["status", "actual", "result"]].tolist() == ["graded", 40, "higher"]
    assert g.loc["abbrev", ["status", "actual", "result"]].tolist() == ["graded", 43, "higher"]
    assert g.loc["map1", ["status", "actual", "result"]].tolist() == ["graded", 21, "higher"]
    assert g.loc["map2", ["status", "actual", "result"]].tolist() == ["graded", 22, "lower"]
    assert g.loc["maps13", ["status", "actual", "result"]].tolist() == ["graded", 66, "higher"]
    assert g.loc["goblin", ["status", "actual", "result"]].tolist() == ["graded", 38, "higher"]


def test_same_prop_on_both_books_is_graded_on_each():
    history = pd.DataFrame([{**prop("ud", "ZywOo", "kills", 37.5), "book": "underdog", "odds_type": "standard"},
                            {**prop("pp", "ZywOo", "kills", 38.5), "book": "prizepicks", "odds_type": "standard"}])
    g = grade(history, STATS, now=NOW, tz=NY).set_index("line_id")
    assert g.loc["ud", ["book", "result"]].tolist() == ["underdog", "higher"]
    assert g.loc["pp", ["book", "result"]].tolist() == ["prizepicks", "lower"]


def test_dated_team_rename_lp_to_barca():
    """HLTV renamed LP (13304) to BARCA (14107), same five players; PrizePicks still listed 'LP vs paiN'
    (2026-10-21 14:00 UTC = HLTV 2399805 paiN vs BARCA). Only from 2026-10-21, only when LP has no match of its
    own near the start, only when BARCA has exactly one match against the player's team - never an alias."""
    day = date(2026, 10, 21)

    def pain(matchid, number, player, k, opponent="BARCA", opponentid=14107, d=day):
        return {**stat(matchid, number, player, k, k // 2, team="paiN", opponent=opponent, day=d),
                "teamid": 4773, "opponentid": opponentid}

    five = {"zmb": 14010, "pancc": 16314, "Alisson": 20521, "happ": 21284, "divine": 23550}   # HLTV ids, LP and BARCA

    def barca(matchid, lineup, d=day):
        return [{**stat(matchid, n, nick, 15, 7, team="BARCA", opponent="paiN", day=d), "playerid": pid,
                 "teamid": 14107, "opponentid": 4773} for n in (1, 2) for nick, pid in lineup.items()]

    stats = pd.DataFrame([pain(2399805, 1, "biguzera", 20), pain(2399805, 2, "biguzera", 18)] + barca(2399805, five))
    line = dict(team="paiN", opponent="LP", start="2026-10-21 10:00", seen="2026-10-21 09:00")
    now = datetime(2026, 10, 23, 12, tzinfo=timezone.utc)
    g = grade(pd.DataFrame([prop("p", "biguzera", "kills", 35.5, **line)]), stats, now=now, tz=NY).iloc[0]
    assert (g["status"], g["actual"], g["matchid"]) == ("graded", 38, 2399805) and "BARCA on HLTV since 2026-10-20" in g["note"]

    # effective 2026-10-20 18:00 UTC (the team's announcement): 14:00 EDT = 18:00 UTC settles, 13:30 EDT does not
    late = stats.assign(date=date(2026, 10, 20))
    for at, want in (("2026-10-20 14:00", "graded"), ("2026-10-20 13:30", "no_match")):   # before: not renamed, LP has no match
        r = grade(pd.DataFrame([prop("p", "biguzera", "kills", 35.5, **dict(line, start=at, seen="2026-10-20 09:00"))]), late,
                  now=now, tz=NY).iloc[0]
        assert r["status"] == want, (at, r["note"])

    # settlement needs BARCA's lineup to hold >= 4 of the five: one change still settles, three new players do not
    four = dict(list(five.items())[:4], newguy=31000)
    ok4 = pd.DataFrame([pain(2399805, 1, "biguzera", 20), pain(2399805, 2, "biguzera", 18)] + barca(2399805, four))
    assert grade(pd.DataFrame([prop("p", "biguzera", "kills", 35.5, **line)]), ok4, now=now, tz=NY).iloc[0]["status"] == "graded"
    other5 = dict(list(five.items())[:2], a=31001, b=31002, c=31003)
    bad = pd.DataFrame([pain(2399805, 1, "biguzera", 20), pain(2399805, 2, "biguzera", 18)] + barca(2399805, other5))
    assert grade(pd.DataFrame([prop("p", "biguzera", "kills", 35.5, **line)]), bad, now=now, tz=NY).iloc[0]["status"] == "pending"
    noids = stats.drop(columns=["playerid"])
    assert grade(pd.DataFrame([prop("p", "biguzera", "kills", 35.5, **line)]), noids, now=now, tz=NY).iloc[0]["status"] == "pending"

    # an LP fixture before the rename (Galorys vs LP 2026-10-14, LP 13304 itself) settles on LP's own match as always
    lp14 = pd.DataFrame([{**stat(2399205, n, "tomate", 20, 9, team="Galorys", opponent="LP", day=date(2026, 10, 14)),
                          "teamid": 12677, "opponentid": 13304} for n in (1, 2)])
    r = grade(pd.DataFrame([prop("g", "tomate", "kills", 35.5, team="Galorys", opponent="LP", start="2026-10-14 17:00",
                                 seen="2026-10-14 09:00")]), lp14, now=now, tz=NY).iloc[0]
    assert (r["status"], r["matchid"]) == ("graded", 2399205) and "BARCA" not in r["note"]

    before = dict(line, start="2026-10-20 10:00", seen="2026-10-20 09:00")          # before the rename date
    early = stats.assign(date=date(2026, 10, 20))
    assert grade(pd.DataFrame([prop("p", "biguzera", "kills", 35.5, **before)]), early, now=datetime(2026, 10, 21, 12, tzinfo=timezone.utc),
                 tz=NY).iloc[0]["status"] == "pending"   # unresolved, as before the rule

    lp_played = pd.concat([stats, pd.DataFrame([{**stat(2399999, 1, "zmb", 10, 5, team="LP", opponent="Galorys", day=day),
                                                 "teamid": 13304, "opponentid": 12677}])])
    r = grade(pd.DataFrame([prop("p", "biguzera", "kills", 35.5, **line)]), lp_played, now=now, tz=NY).iloc[0]
    assert r["status"] == "pending", r["note"]

    two = pd.concat([stats, pd.DataFrame([pain(2399806, 1, "biguzera", 9), pain(2399806, 2, "biguzera", 9)])])
    assert grade(pd.DataFrame([prop("p", "biguzera", "kills", 35.5, **line)]), two, now=now, tz=NY).iloc[0]["status"] == "pending"   # unresolved, as before the rule

    other = dict(line, opponent="LPX Gaming")                                          # not the renamed team
    assert grade(pd.DataFrame([prop("p", "biguzera", "kills", 35.5, **other)]), stats, now=now, tz=NY).iloc[0]["status"] == "pending"   # unresolved, as before the rule


def test_load_stats_gives_each_player_the_other_team_as_opponent(db):
    from hltv_scraper.props.grade import load_stats

    with db.con, db.con.cursor() as cur:
        cur.execute("INSERT INTO teams VALUES (1, 'Vitality'), (2, '1win')")
        cur.execute("INSERT INTO players VALUES (10, 'ZywOo'), (20, 'Boombl4')")
        cur.execute("INSERT INTO match_overview VALUES (100, 'e', '2026-10-03')")
        cur.execute("INSERT INTO matches VALUES (100, 1, 0, 0, 2), (100, 2, 0, 0, 0)")
        cur.execute("INSERT INTO match_maps VALUES (100, 1, 1, 7)")
        cur.execute("INSERT INTO player_stats (matchid, playerid, teamid, mapid, sideid, k) "
                    "VALUES (100, 10, 1, 1, 0, 21), (100, 20, 2, 1, 0, 15)")
    df = load_stats(db, date(2026, 10, 2), date(2026, 10, 4)).set_index("player")
    assert df.loc["ZywOo", "opponent"] == "1win" and df.loc["ZywOo", "opponentid"] == 2
    assert df.loc["Boombl4", "opponent"] == "Vitality" and df.loc["Boombl4", "opponentid"] == 1

def _both_sides(book_a="XMETA", book_b="VELQOR", actual_a="XMETA", actual_b="Saint Sinners"):
    history, data = [], []
    for idx, (team, opp, left, right) in enumerate([(book_a, book_b, actual_a, actual_b),
                                                     (book_b, book_a, actual_b, actual_a)]):
        for i in range(5):
            pid = idx*5+i+1
            name = f"player{pid}"
            history.append(prop(str(pid), name, "headshots", 14.5, team=team, opponent=opp))
            for num in [1,2]:
                data.append(dict(stat(101,num,name,15,7,team=left,opponent=right),playerid=pid))
    return pd.DataFrame(history), pd.DataFrame(data)


def test_renamed_opponent_requires_both_unique_lineups():
    history, data = _both_sides()
    def first(h, s):
        return grade(h,s,now=NOW,tz=NY).set_index("line_id").loc["1"]
    row = first(history, data)
    assert (row.status,row.matchid,row.actual) == ("graded",101,14)
    assert "both lineups" in row.note
    assert first(history.iloc[:-1],data).status == "no_match"
    assert first(history, pd.concat([data,data.assign(matchid=102)],ignore_index=True)).status == "no_match"
    assert first(history, data.iloc[:-1]).status == "no_match"
    assert first(history, data.assign(date=date(2026,10,4))).status == "no_match"
    history.loc[9,"seen_at"] = "2026-10-03 12:00"
    assert first(history,data).status == "no_match"


def test_dnp_with_abbreviation_needs_nine_witnesses():
    history,data=_both_sides("Nice Try","Acend","NT","Acend")
    history.loc[0,"player"]="subbed"
    row=grade(history,data,now=NOW,tz=NY).set_index("line_id").loc["1"]
    assert (row.status,row.matchid)==("void",101)
    history.loc[2,"player"]="other"
    assert grade(history,data,now=NOW,tz=NY).set_index("line_id").loc["1"].status=="no_match"


def test_full_walkover_only_at_confirmed_time():
    lines = [prop(str(i),"Lake","headshots",13.5,team="M80",opponent="ZOTIX",
                  start=f"2026-12-17 06:0{i}",seen="2026-12-16 20:00") for i in range(2)]
    g=grade(pd.DataFrame(lines),STATS,now=datetime(2026,12,24,tzinfo=timezone.utc),tz=NY)
    assert set(g.status)=={"void","no_match"} and g.actual.isna().all()


def test_reviewed_default_uses_both_teams_time_and_no_played_maps():
    lines = [prop(str(i), "Bench", "headshots", 13.5, team=t, opponent=o,
                  start="2026-12-04 " + h, seen="2026-12-03 20:00")
             for i, (t, o, h) in enumerate([
                 ("Johnny Speeds", "Hype Tech", "13:00"), ("Hype Tech", "Johnny Speeds", "13:10"),
                 ("Johnny Speeds", "Hype Tech", "13:01"), ("Johnny Speeds", "Other", "13:00")])]
    g = grade(pd.DataFrame(lines), STATS, now=datetime(2026,12,24,tzinfo=timezone.utc), tz=NY).set_index("line_id")
    assert list(g.loc[["0","1"],"matchid"]) == [2400837, 2400837]
    assert list(g.loc[["0","1","2","3"],"status"]) == ["void","void","no_match","no_match"]
    assert g.actual.isna().all()
    g = grade(pd.DataFrame(lines[:1]), STATS.assign(matchid=2400837),
              now=datetime(2026,12,24,tzinfo=timezone.utc), tz=NY)
    assert g.iloc[0].status == "no_match"


def test_sponsor_spelling_only_with_exact_id_complete_map_and_one_match():
    history,data = _both_sides("G2 Ares", "BET-M 33", "G2 Ares", "33")
    data["teamid"] = data.team.map({"G2 Ares": 12889, "33": 13297})
    one = history.iloc[:1]
    def result(s):
        return grade(one, s, now=NOW, tz=NY).iloc[0]
    assert result(data).actual == 14
    assert result(data[data.playerid != 10]).status == "no_match"
    assert result(data.assign(teamid=500)).status == "no_match"
    assert result(data.assign(date=date(2026,10,4))).status == "no_match"
    assert result(pd.concat([data,data.assign(matchid=102)],ignore_index=True)).status == "no_match"
    one = one.assign(player="Replacement")
    assert result(data).status == "no_match"


def test_young27_substitute_requires_both_rosters():
    history,data = _both_sides("Young27", "WW Team", "Y27", "WW")
    data["teamid"] = data.team.map({"Y27": 14025, "WW": 12967})
    history.loc[0,"player"]="subbed"
    def first(h):
        return grade(h,data,now=NOW,tz=NY).set_index("line_id").loc["1"]
    assert first(history).status == "void"
    assert first(history.iloc[:-1]).status == "no_match"


def test_verified_player_name_needs_both_ids_and_exact_club():
    h,s = _both_sides("Nuclear TigeRES", "WW", "Nuclear TigeRES", "WW")
    s["teamid"] = s.team.map({"Nuclear TigeRES":13027, "WW":12967})
    s.loc[s.playerid==1, ["player","playerid"]] = ["ayuki",25807]
    h = h.iloc[:1].assign(player="ayukiii")
    def first(lines,stats):
        return grade(lines,stats,now=NOW,tz=NY).iloc[0]
    row = first(h,s)
    assert row.status == "graded" and row.actual == 14 and "player ID" in row.note
    assert first(h,s.assign(playerid=9988)).status != "graded"
    assert first(h,s.assign(teamid=4999)).status != "graded"
