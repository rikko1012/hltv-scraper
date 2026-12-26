"""Distinguish an actual no-play from a missing roster and an ambiguous fixture."""
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from hltv_scraper.props.grade import grade, load_stats


DAY = date(2026, 12, 25)
NOW = datetime(2026, 12, 26, tzinfo=timezone.utc)


def board(mid=1, value=3, team="Falcons", opponent="Spirit", a=101, b=202, maps=2):
    return pd.DataFrame([
        dict(matchid=mid, date=DAY, number=n, listed_maps=maps, playerid=pid, player=f"nick{pid}",
             team=team if pid <= 5 else opponent, teamid=a if pid <= 5 else b,
             opponent=opponent if pid <= 5 else team, opponentid=b if pid <= 5 else a,
             k_page=10, k_stats=10, hs=value)
        for n in range(1, maps + 1) for pid in range(1, 11)])


def line(**changes):
    return dict(dict(book="underdog", line_id="1", player="nick1", team="Falcons", opponent="Spirit",
                     market="headshots", maps="1-2", line=10, start_time="2026-12-25 12:00",
                     seen_at="2026-12-25 10:00"), **changes)


def settle(stats, **changes):
    return grade(pd.DataFrame([line(**changes)]), stats, now=NOW).iloc[0]


def unconfirmed(row):
    assert row.status in ("pending", "no_match") and pd.isna(row.actual) and not row.result and not row.map_values


def test_rematches_cannot_flip_a_result_when_db_order_changes():
    one, two = board(), board(2, 7)
    for stats in [pd.concat([one, two]), pd.concat([two, one])]:
        r = settle(stats)
        unconfirmed(r)
        assert pd.isna(r.matchid)
        unconfirmed(settle(stats, player="unknown"))
    # A single nearer match and an exact opponent match retain their results.
    assert settle(pd.concat([one, two.assign(date=date(2026, 12, 24))])).actual == 6
    assert settle(pd.concat([one, board(2, 7, opponent="Liquid")])).actual == 6


def test_attendance_does_not_select_the_wrong_meeting():
    earlier = board()
    later = board(2, 7).replace({"player": {"nick1": "standin"}, "playerid": {1: 55}})
    unconfirmed(settle(pd.concat([earlier, later])))
    earlier["hltv_start"] = pd.Timestamp("2026-12-25 09:00Z")
    later["hltv_start"] = pd.Timestamp("2026-12-25 12:00Z")
    unconfirmed(settle(pd.concat([earlier, later])))
    assert settle(pd.concat([earlier, later]), player="nick2").actual == 14


def test_team_validation_cannot_redirect_an_offer_to_another_day():
    wrong = board(team="Another Squad")
    prior = board(2, 7).assign(date=date(2026, 12, 24))
    for rows in [pd.concat([prior, wrong]), pd.concat([wrong, prior])]:
        unconfirmed(settle(rows))


def test_exact_kickoff_resolves_both_meetings_even_through_the_player_alias_cache():
    first = pd.Timestamp("2026-12-25T12:00:00Z")
    later = first + pd.Timedelta(hours=4)
    one = board(team="Magic", a=13592).assign(hltv_start=first)
    two = board(2, 7, team="Magic", a=13592).assign(hltv_start=later)
    for s in (one, two):
        s.loc[s.playerid == 1, ["playerid", "player"]] = [20700, "lattykk"]
    offers = pd.DataFrame([line(line_id=str(i), team="Magic", player="latt1kk", start_time=t.strftime("%Y-%m-%d %H:%M"))
                           for i, t in enumerate((first, later))])
    for stats in (pd.concat([one, two]), pd.concat([two, one])):
        result = grade(offers, stats, now=NOW)
        assert result.matchid.tolist() == [1, 2]
        assert result.actual.tolist() == [6, 14]
        assert settle(stats, player="nick2", team="Magic").actual == 6
        unconfirmed(settle(stats.assign(hltv_start=first), team="Magic", player="nick2"))
        unconfirmed(settle(stats.assign(hltv_start=first), team="Magic", player="latt1kk"))
        unconfirmed(settle(stats, team="Magic", player="latt1kk", start_time="2026-12-25 12:01"))


def test_magic_alias_uses_the_recorded_match_time_even_if_another_meeting_is_loaded_first():
    first = board(2401325, team="magic", opponent="fnatic", a=13592, b=4991, maps=3)
    second = board(2401328, team="magic", opponent="fnatic", a=13592, b=4991, maps=4)
    for s, day, values in [(first, 17, [6, 7, 3]), (second, 18, [2, 3, 5, 6])]:
        s["date"] = date(2026, 12, day)
        s.loc[s.playerid == 1, "hs"] = values
        s.loc[s.playerid == 1, ["playerid", "player"]] = [20700, "lattykk"]
    args = dict(team="magic", opponent="Fnatic", player="latt1kk", start_time="2026-12-18 18:00",
                seen_at="2026-12-18 17:20", maps="1-3", line=16.5)
    for s in (pd.concat([first, second]), pd.concat([second, first]), second):
        result = settle(s, **args)
        assert result.matchid == 2401328 and result.map_values == "2+3+5" and result.actual == 10
    unconfirmed(settle(first, **args))
    unconfirmed(settle(second.replace({"opponentid": {4991: 2}, "teamid": {4991: 2}}), **args))
    unconfirmed(settle(second.assign(hltv_start=pd.Timestamp("2026-12-18 18:05Z")), **args))
    args.update(start_time="2026-12-17 14:00", seen_at="2026-12-17 13:20", maps="1-2")
    assert settle(pd.concat([second, first]), **args).map_values == "6+7"


@pytest.mark.parametrize("first,second,team,book,opponent,a,b,day,time1,time2", [
    (2400707, 2400710, "Sangal", "Sangal Esports", "Iberian Soul", 10333, 13104, 1, "11:00", "17:30"),
    (2400717, 2400720, "GamerLegion", "GamerLegion", "SAW", 9928, 10567, 3, "11:00", "17:20"),
    (2401369, 2401376, "Lynn Vision", "Lynn Vision Gaming", "100RA", 8840, 13718, 19, "04:00", "11:45"),
])
def test_same_day_repeated_pairings_match_archived_utc_kickoffs(
        first, second, team, book, opponent, a, b, day, time1, time2):
    d = date(2026, 12, day)
    one = board(first, 3, team, opponent, a, b).assign(date=d)
    two = board(second, 7, team, opponent, a, b).assign(date=d)
    for s in [pd.concat([one, two]), pd.concat([two, one])]:
        args = dict(team=book, opponent=opponent, seen_at=f"{d} 02:00", maps="1")
        assert settle(s, **args, start_time=f"{d} {time1}").matchid == first
        assert settle(s, **args, start_time=f"{d} {time2}").matchid == second
        unconfirmed(settle(s, **args, start_time=f"{d} 11:01"))
        unconfirmed(settle(two, **args, start_time=f"{d} {time1}"))


@pytest.mark.parametrize("mid,tid,ids", [
    (2400390, 14124, [21369, 21689, 24114, 24726, 24818, 26540]),
    (2401038, 12609, [18924, 22450, 23636, 23638, 24476, 26937]),
    (2401331, 9942, [12588, 14956, 16668, 18195, 18738, 26033]),
])
def test_reviewed_mid_map_substitutions_must_have_all_six_exact_ids(mid, tid, ids):
    s = board(mid=mid, a=tid)
    s["playerid"] = s.playerid.replace(dict(enumerate(ids[:5], 1)))
    full = pd.concat([s, s.iloc[:1].assign(player="sub", playerid=ids[-1])], ignore_index=True)
    assert settle(full).actual == 6
    unconfirmed(settle(s))
    unconfirmed(settle(full.assign(matchid=42)))
    unconfirmed(settle(full.replace({"playerid": {ids[-1]: 777}})))
    unconfirmed(settle(full.drop(5)))


def test_november_bielany_offers_resolve_by_day_and_verified_player_id():
    first = board(2400304, 5, "9INE", "6yuBoJlbl", 10278, 14079, maps=3)
    second = board(2400317, 7, "9INE", "6yuBoJlbl", 10278, 14079, maps=3)
    for s, day in ((first, 7), (second, 8)):
        s["date"] = date(2026, 11, day)
        s.loc[s.playerid == 1, ["player", "playerid"]] = ["b1elany", 20637]
    args = dict(player="bielany", team="9INE", opponent="6yuBoJlbl", line=16.5, seen_at="2026-11-07 10:00")
    for s in (pd.concat([first, second]), pd.concat([second, first])):
        assert settle(s, **args, start_time="2026-11-07 14:00").matchid == 2400304
        assert settle(s, **args, start_time="2026-11-08 14:00").matchid == 2400317
        unconfirmed(settle(s, **args, start_time="2026-11-08 14:01"))
    unconfirmed(settle(first, **args, start_time="2026-11-08 14:00"))
    unconfirmed(settle(second.replace({"playerid": {20637: 88}}), **args, start_time="2026-11-08 14:00"))


@pytest.mark.parametrize("mid,dt,tid,oid,official,opp,book,book_opp", [
    (2398979, "10-08 09:00", 13619, 9928, "BET-M", "GamerLegion", "BET-M 33", "GamerLegion"),
    (2399052, "10-10 10:00", 6667, 10371, "FaZe", "NAVI Junior", "FaZe Clan", "Natus Vincere Junior"),
    (2399136, "10-15 10:00", 9215, 12878, "MIBR", "BC.Game", "Made in Brazil", "BC.Game Esports"),
    (2399932, "10-30 09:00", 13993, 13181, "Toobisie", "BASEMENT BOYS", "Teletubisie", "BASEMENT BOYS"),
])
def test_historical_team_labels_require_the_right_ids_and_exact_book_kickoff(
        mid, dt, tid, oid, official, opp, book, book_opp):
    start = pd.Timestamp("2026-" + dt)
    s = board(mid, 5, official, opp, tid, oid).assign(date=start.date())
    args = dict(team=book, opponent=book_opp, start_time=str(start), seen_at=str(start - pd.Timedelta(hours=1)))
    assert settle(s, **args).matchid == mid
    unconfirmed(settle(s, **{**args, "start_time": str(start + pd.Timedelta(minutes=1))}))
    unconfirmed(settle(s.replace({"teamid": {tid: 13297}, "opponentid": {tid: 13297}}), **args))
    unconfirmed(settle(s.replace({"teamid": {tid: oid, oid: tid}, "opponentid": {tid: oid, oid: tid}}), **args))
    if mid == 2398979:
        unconfirmed(settle(s.assign(matchid=999), **args))


def test_missing_first_slot_requires_confirmed_forfeit_and_all_actual_maps():
    series = board().assign(number=lambda s: s.number + 1)
    unconfirmed(settle(series))
    official = series.assign(forfeited_maps=1)
    for selection in ("1", "1-2", "1-3"):
        r = settle(official, maps=selection)
        assert r.status == "void" and pd.isna(r.actual)
    unconfirmed(settle(official.iloc[:10]))
    unconfirmed(settle(official.drop(19)))
    unconfirmed(settle(official, team="Another Squad"))


def test_ambiguous_fixtures_age_out_as_unmatched_but_known_incomplete_maps_stay_pending():
    later = NOW + pd.Timedelta(days=3)
    history = pd.DataFrame([line()])
    tied = pd.concat([board(), board(2, 7)])
    result = grade(history, tied, now=later).iloc[0]
    assert result.status == "no_match" and pd.isna(result.matchid)
    partial = grade(history, board().drop(10), now=later).iloc[0]
    assert partial.status == "pending" and partial.matchid == 1


@pytest.mark.parametrize("change", [
    dict(team="Another Squad"), dict(team=""), dict(opponent=""), dict(player=None),
    dict(player="unlisted"), dict(maps="not listed"), dict(maps="1-unknown"),
])
def test_an_unmapped_line_is_neither_a_grade_nor_a_void(change):
    unconfirmed(settle(board(), **change))


def test_every_played_map_needs_both_rosters_and_one_identity_per_athlete():
    s = board()
    for bad in [s.drop(10), s.drop(19), s.iloc[:10], s.assign(listed_maps=3),
                s.assign(number=s.number.replace({2: 3})), pd.concat([s, s.iloc[:1]]),
                s.assign(teamid=101), s.assign(opponentid=101), s.assign(playerid=100)]:
        unconfirmed(settle(bad))
        unconfirmed(settle(bad, maps="1-3"))
    s.loc[10, "playerid"] = 555
    unconfirmed(settle(s))  # same nickname, different HLTV IDs on maps 1 and 2
    s.loc[10, "player"] = "standin"
    assert settle(s).status == "void"  # a genuine substitution on a complete second map
    assert settle(board(maps=1)).status == "void"
    assert settle(board(), maps="1-3").actual == 6
    assert settle(board(maps=3), maps="1-3").actual == 9


def test_incomplete_headshots_wait_only_on_the_affected_map():
    s = board()
    s.loc[19, "hs"] = None  # somebody else's missing HS cannot certify this map
    r = settle(s)
    unconfirmed(r)
    assert r.note == "headshots for map 2 not scraped yet"
    assert settle(s, maps="1").actual == 3
    assert settle(s, market="kills").actual == 20
    s.loc[19, "hs"] = 11
    unconfirmed(settle(s))


def test_absence_on_complete_team_needs_pregame_witnesses():
    stats = board()
    offers = pd.DataFrame([line(player="Bench" if r.playerid == 1 else r.player, line_id=str(r.playerid),
                                team=r.team, opponent=r.opponent)
                           for r in stats[stats.number == 1].itertuples()])

    def first(history):
        return grade(history, stats, now=NOW).set_index("line_id").loc["1"]

    assert first(offers).status == "void"
    unconfirmed(first(offers.iloc[:-1]))
    offers.loc[9, "seen_at"] = "2026-12-25 12:01"
    unconfirmed(first(offers))


def test_historical_no_play_is_bound_to_the_exact_offer_and_player_id():
    stats = board(mid=2400960, team="Turma do Pagode", opponent="Low Cortisol", a=9686, b=14051)
    stats["date"] = date(2026, 12, 3)
    args = dict(team="Turma do Pagode", opponent="Low Cortisol BR", player="matios",
                start_time="2026-12-03 22:00", seen_at="2026-12-03 21:58")
    assert settle(stats, **args).status == "void"
    for changed in (dict(player="missing"), dict(start_time="2026-12-03 22:01"),
                    dict(seen_at="2026-12-03 22:01"), dict(team="Turma do Pagode Academy")):
        unconfirmed(settle(stats, **{**args, **changed}))
    for altered in (stats.drop(19), stats.assign(matchid=123), stats.assign(date=date(2026, 12, 4)),
                    stats.replace({"teamid": {9686: 1}, "opponentid": {9686: 1}}),
                    stats.replace({"playerid": {1: 20897}}), stats.replace({"playerid": {6: 20897}})):
        unconfirmed(settle(altered, **args))


@pytest.mark.parametrize("mid,team,opp,tid,oid,listed,official,pid,kickoff,line_value,values", [
    (2400716, "EYEBALLERS", "BIG", 11737, 7532, "Rolf", "Ro1f", 21012, "12-03 11:00", 13.5, [10, 2]),
    (2401185, "ILLYRIANS", "9INE", 11719, 10278, "rosonerri", "rosoneriii", 23300, "12-17 15:30", 10.5, [9, 3]),
])
def test_reviewed_spelling_uses_the_id_and_team_on_both_scoreboards(
        mid, team, opp, tid, oid, listed, official, pid, kickoff, line_value, values):
    start = pd.Timestamp("2026-" + kickoff)
    s = board(mid=mid, team=team, opponent=opp, a=tid, b=oid).assign(date=start.date())
    s.loc[s.playerid == 1, "hs"] = values
    s.loc[s.playerid == 1, ["playerid", "player"]] = [pid, official]
    args = dict(player=listed, team=team, opponent=opp, start_time=str(start), line=line_value,
                seen_at=str(start - pd.Timedelta(hours=1)))
    r = settle(s, **args)
    assert (r.status, r.actual, r.matchid) == ("graded", 12, mid)
    for changed in (dict(book="prizepicks"), dict(line=14.5), dict(maps="1"),
                    dict(start_time=str(start + pd.Timedelta(minutes=1)))):
        unconfirmed(settle(s, **{**args, **changed}))
    unconfirmed(settle(s.replace({"playerid": {pid: 6_000}}), **args))
    unconfirmed(settle(s.assign(matchid=1), **args))
    unconfirmed(settle(s.drop(19), **args))
    unconfirmed(settle(s.replace({"teamid": {tid: 77}, "opponentid": {tid: 77}}), **args))


@pytest.mark.parametrize("mid,team,opp,tid,oid,nick,pid,kickoff,line_value,day", [
    (2401107, "GenOne", "NT", 11609, 14007, "fakerealityy", 24672, "09:00", 16.5, 19),
    (2401107, "GenOne", "NT", 11609, 14007, "onestly", 25458, "09:00", 10.5, 19),
    (2401388, "Marsborne", "Without a Roof", 13124, 6914, "steel", 7253, "00:30", 13.5, 18),
])
def test_reviewed_side_conflict_never_transfers_player_stats(
        mid, team, opp, tid, oid, nick, pid, kickoff, line_value, day):
    s = board(mid=mid, team=team, opponent=opp, a=tid, b=oid).assign(date=date(2026, 12, day))
    s.loc[s.playerid == 6, ["playerid", "player"]] = [pid, nick]
    args = dict(player=nick, team=team, opponent=opp, start_time=f"2026-12-19 {kickoff}", line=line_value,
                seen_at="2026-12-18 21:00")
    r = settle(s, **args)
    assert r.status == "void" and pd.isna(r.actual) and not r.map_values and not r.result
    assert "other team" in r.note
    unconfirmed(settle(s.replace({"playerid": {pid: 6_000}}), **args))
    unconfirmed(settle(s.assign(matchid=1), **args))
    unconfirmed(settle(s.drop(19), **args))
    unconfirmed(settle(s, **{**args, "book": "prizepicks"}))
    unconfirmed(settle(s, **{**args, "start_time": "2026-12-19 09:01"}))


def test_a_documented_book_clock_shift_cannot_transfer_to_a_different_day():
    stats = board(mid=2401386, team="Without a Roof", opponent="DETONATE", a=6914, b=11336)
    stats["date"] = date(2026, 12, 16)
    args = dict(team="Without a Roof", opponent="DETONATE", player="FaNg",
                start_time="2026-12-17 00:30", seen_at="2026-12-16 22:00")
    assert settle(stats, **args).status == "void"
    unconfirmed(settle(stats.assign(date=date(2026, 12, 17)), **args))


def test_both_sides_of_a_team_rename_have_the_same_evidence():
    stats = board(team="New Sponsor")
    offers = pd.DataFrame([line(player=r.player, line_id=str(r.playerid), team=r.team, opponent=r.opponent)
                           for r in board().iloc[:10].itertuples()])
    all_rows = grade(offers, stats, now=NOW)
    assert all_rows.actual.tolist() == [6] * 10
    unconfirmed(grade(offers.iloc[:-1], stats, now=NOW).set_index("line_id").loc["1"])


def test_id_bound_names_must_not_fall_back_to_fuzzy_spelling():
    s = board(team="Magic", a=13592)
    s.loc[s.playerid == 1, ["playerid", "player"]] = [20700, "lattykk"]
    mapped = dict(player="latt1kk", team="Magic")
    assert settle(s, **mapped).actual == 6
    unconfirmed(settle(s.replace({"playerid": {20700: 999}}), **mapped))
    unconfirmed(settle(board(team="Y27", a=999), team="Young27"))
    assert settle(board(team="Y27", a=14025), team="Young27").actual == 6


def test_dated_team_transfer_is_checked_on_both_sides():
    s = board(team="BARCA", opponent="paiN", a=14107, b=4773)
    s.playerid = s.playerid.replace(dict(enumerate([14010, 16314, 20521, 21284, 23550], 1)))
    assert settle(s, team="LP", opponent="paiN").actual == 6
    assert settle(s, player="nick6", team="paiN", opponent="LP").actual == 6
    changed = s.replace({"playerid": {14010: 111, 16314: 222}})
    unconfirmed(settle(changed, team="LP", opponent="paiN"))
    unconfirmed(settle(changed, player="nick6", team="paiN", opponent="LP"))


def test_db_map_with_no_player_rows_does_not_disappear_from_series(db):
    from test_hs_scoreboard import MID, seed
    d = seed(db)
    today = date.fromisoformat(d["date"])
    with db.con, db.con.cursor() as cur:
        cur.execute("DELETE FROM player_stats WHERE matchid=%s AND mapid=4", (MID,))
        cur.execute("""INSERT INTO map_headshots SELECT 81,matchid,playerid,k,5
                       FROM player_stats WHERE mapid=7""")
    stats = load_stats(db, today, today)
    assert set(stats.number) == {1} and set(stats.listed_maps) == {2}
    offer = line(team="East", opponent="West", start_time=f"{today} 12:00", seen_at=f"{today} 10:00")
    tomorrow = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc) + pd.Timedelta(days=1)
    unconfirmed(grade(pd.DataFrame([offer]), stats, now=tomorrow).iloc[0])
