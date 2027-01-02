"""HLTV 2401432, Chinggis Warriors vs Avengers, 2027-01-02: a misread name and two stand-ins.

Underdog listed "Ian" (capital I) for HLTV's "lan" (lowercase L), so his kills were void as
"did not play" and his headshots stayed pending. cool4st and fury5k were listed but did not play.
"""
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from hltv_scraper.props.grade import grade

NOW = datetime(2027, 1, 2, 12, tzinfo=timezone.utc)
CW, AVENGERS = (12646, "Chinggis Warriors"), (14172, "Avengers")
# Kills per map from the match page.
KILLS = {
    CW: {25510: ("tikuak", 22, 18), 18638: ("sk0R", 25, 14), 19229: ("ROUX", 20, 10),
         24303: ("hoolig4n", 18, 6), 19828: ("Redka", 8, 6)},
    AVENGERS: {16768: ("lan", 27, 24), 23906: ("ProKiller", 24, 15), 19681: ("ChildKing", 21, 15),
               19735: ("Roninbaby", 20, 12), 24306: ("3gl", 19, 13)},
}
LISTED = {"Chinggis Warriors": ("cool4st", "fury5k", "ROUX", "sk0R", "tikuak"),
          "Avengers": ("3gl", "ChildKing", "Ian", "ProKiller", "Roninbaby")}


def stats():
    return pd.DataFrame([
        dict(matchid=2401432, date=date(2027, 1, 2), number=n, listed_maps=2, forfeited_maps=0,
             playerid=pid, player=row[0], team=team, teamid=tid, opponent=rival, opponentid=rid,
             opponent_score=0 if team == "Avengers" else 2, k_page=row[n], k_stats=row[n], hs=5)  # hs: made up
        for (tid, team), (rid, rival) in ((CW, AVENGERS), (AVENGERS, CW))
        for pid, row in KILLS[tid, team].items() for n in (1, 2)])


def settle(data, player, market, start="2027-01-02 05:00"):
    offers = [dict(book="underdog", line_id=f"{market}-{name}", player=name, team=team, opponent=rival,
                   market=market, maps="1-2", line=33.5 if market == "kills" else 10.5,
                   start_time=start, seen_at="2027-01-02 03:57")
              for team, rival in (("Avengers", "Chinggis Warriors"), ("Chinggis Warriors", "Avengers"))
              for name in LISTED[team]]
    return grade(pd.DataFrame(offers), data, now=NOW).set_index("player").loc[player]


def test_capital_i_listing_settles_on_the_verified_player():
    kills = settle(stats(), "Ian", "kills")
    assert (kills.status, kills.result, kills.actual, kills.map_values) == ("graded", "higher", 51, "27+24")
    heads = settle(stats(), "Ian", "headshots")
    assert (heads.status, heads.actual) == ("graded", 10)


@pytest.mark.parametrize("change", [{"playerid": {16768: 99}}, {"teamid": {14172: 99}, "opponentid": {14172: 99}}])
def test_the_listing_needs_both_hltv_ids(change):
    assert settle(stats().replace(change), "Ian", "headshots").status == "pending"


@pytest.mark.parametrize("player,pid", [("cool4st", 19537), ("fury5k", 21428)])
def test_listed_players_who_did_not_play_are_void(player, pid):
    row = settle(stats(), player, "headshots")
    assert row.status == "void" and row.matchid == 2401432 and pd.isna(row.actual)
    # Another kickoff, an incomplete scoreboard or the player himself under any name proves nothing.
    assert settle(stats(), player, "headshots", "2027-01-02 05:10").status == "pending"
    assert settle(stats().iloc[1:], player, "headshots").status == "pending"
    assert settle(stats().replace({"playerid": {19828: pid}}), player, "headshots").status == "pending"
