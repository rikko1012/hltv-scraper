"""An in-play forfeit affects only the seven reviewed pregame Maps 1-2 lines."""
from datetime import date
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from hltv_scraper.props.confirmed import WALKOVERS
from hltv_scraper.props.grade import grade
from test_hs_grade_safety import NOW, board, line, unconfirmed


START = pd.Timestamp("2026-10-07 21:00Z")
DAY = date(2026, 10, 7)
NY = ZoneInfo("America/New_York")
MID = 2399183
PICKS = [
    ("Alisson", "11a796a4-fba5-4e83-a0e3-b494414093a6", 15.5, "LP"),
    ("Thuister", "7a918c68-bf0d-4b99-b603-21b5c94b6e2e", 12.5, "Metanoia Wolves"),
    ("Tineu", "f9f70e97-2d38-4ac3-831e-a905e7990585", 10.5, "Metanoia Wolves"),
    ("divine", "90b04aa0-5878-410f-88fb-2330e155cdbb", 9.5, "LP"),
    ("happ", "b63a6782-ca67-43f8-a8e2-8ab06aaacccb", 13.5, "LP"),
    ("khowy", "b52edf60-9a6a-4004-98bd-0fcdbc56b00b", 12.5, "Metanoia Wolves"),
    ("zmb", "0f461db4-74c0-43d8-bad8-ffbec8516b88", 17.5, "LP"),
]


def offers():
    return pd.DataFrame([line(sport="CS2", player=player, line_id=key, line=threshold, team=team,
                              opponent="LP" if team != "LP" else "Metanoia Wolves",
                              odds_type="alt" if player == "happ" else "standard",
                              start_time="2026-10-07 17:00", seen_at="2026-10-07 20:59")
                         for player, key, threshold, team in PICKS])


def replay(history, stats=None, now=NOW, **kwargs):
    return grade(history, board().iloc[:0] if stats is None else stats, now=now, tz=NY, **kwargs)


def test_seven_independently_identified_in_play_forfeits_have_no_scores():
    assert MID not in WALKOVERS.values()
    picks = offers()
    for group in [picks, *(picks.iloc[[i]] for i in range(len(picks)))]:
        result = replay(group)
        assert set(result.line_id) == set(group.line_id)
        assert set(result.status) == {"void"} and set(result.matchid) == {MID}
        assert set(result.hltv_date) == {"2026-10-07"}
        assert result.actual.isna().all() and set(result.result) == set(result.map_values) == {""}
        assert all("during Map 1" in n and "Maps 1-2" in n and "walkover" not in n.lower() for n in result.note)


@pytest.mark.parametrize("change", [
    dict(book="prizepicks"), dict(sport="VAL"), dict(sport=None), dict(market="kills"),
    dict(maps="1"), dict(maps="2"), dict(maps="1-3"), dict(maps="1-2-2"),
    dict(start_time="2026-10-07 17:01"), dict(start_time="2026-10-08 17:00"),
    dict(seen_at="2026-10-07 21:00"), dict(seen_at="2026-10-07 21:01"), dict(seen_at=None),
    dict(team="BARCA"), dict(opponent="Metanoia"), dict(team="Metanoia Wolves", opponent="LP"),
    dict(player="pancc"), dict(player="Aliss0n"), dict(player="divine"), dict(line=15), dict(line=None),
    dict(odds_type="alt"), dict(odds_type=None), dict(line_id="other"), dict(line_id=PICKS[1][1]),
])
def test_no_reuse_when_any_offer_identity_changes(change):
    row = replay(offers().iloc[:1].assign(**change)).iloc[0]
    unconfirmed(row)
    assert pd.isna(row.matchid)


def test_no_premature_void_or_preplay_default():
    history = offers().iloc[:1]
    for stamp in (START - pd.Timedelta(minutes=1), START, START + pd.Timedelta(minutes=1)):
        assert replay(history, now=stamp).iloc[0].status == "pending"
    for mid in (MID, 999):
        r = replay(history, verified_defaults={(START, "lp", "metanoiawolves"): mid}).iloc[0]
        unconfirmed(r)
        assert pd.isna(r.matchid)


def test_conflicting_map_stats_or_archive_cannot_be_silently_reclassified():
    history = offers().iloc[:1]
    old = history.assign(start_utc=START, matchid=MID, status="void", result="", actual=None,
                         map_values="", hltv_date=DAY)
    completed = board(MID, 9, "LP", "METANOIA Wolves", 13304, 13726).assign(date=DAY)
    completed.loc[completed.playerid == 1, "player"] = "Alisson"
    for stats in (completed, completed.iloc[:1], completed.assign(matchid=5),
                  completed.assign(matchid=5, team="Changed", opponent="Other"),
                  completed.assign(matchid=5).drop(columns=["teamid", "opponentid"]),
                  board(MID).assign(date=date(2026, 11, 5))):
        r = replay(history, stats, archived_headshots=old).iloc[0]
        unconfirmed(r)
        assert pd.isna(r.matchid) and "Conflicting" in r.note
    assert replay(history, board(4).assign(date=DAY)).iloc[0].status == "void"


def test_different_offer_or_team_fixture_does_not_change_the_reviewed_line():
    history = offers()
    kills = history.iloc[:1].assign(market="kills", line_id="other")
    other = board(2399187, 8, "LP", "Turma do Pagode", 13304, 9686).assign(date=date(2026, 10, 8))
    other.loc[other.playerid == 1, "player"] = "Alisson"
    results = replay(pd.concat([history, kills], ignore_index=True), other)
    assert len(results) == 8 and len(results[results.status == "void"]) == 7
    unconfirmed(results[results.line_id == "other"].iloc[0])
