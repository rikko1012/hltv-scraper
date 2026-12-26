"""A missing match_maps row must not turn a third map into a sweep or a void."""
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from hltv_scraper.props.grade import grade, load_stats
from test_hs_grade_safety import board, line, settle, unconfirmed


def scored(left, right, maps=2):
    s = board(maps=maps)
    s["opponent_score"] = s.opponentid.map({101: left, 202: right})
    return s


@pytest.mark.parametrize("left,right,maps", [(2, 0, 2), (0, 2, 2), (2, 1, 3), (2, 3, 5)])
def test_series_with_all_played_maps(left, right, maps):
    assert settle(scored(left, right, maps)).actual == 6


@pytest.mark.parametrize("left,right", [(13, 5), (8, 13), (19, 17), (0, 1)])
def test_single_map_may_use_final_rounds_or_a_one_map_win(left, right):
    s = scored(left, right, maps=1)
    assert settle(s, maps="1").actual == 3
    assert settle(s).status == "void"


def test_missing_series_map_blocks_both_scoring_and_voiding():
    # Both scoreboards are complete, but 2–1 says a third was played.
    incomplete = scored(2, 1)
    for maps in ("1", "1-2", "1-3", "3"):
        unconfirmed(settle(incomplete, maps=maps))
    unconfirmed(settle(scored(2, 0, maps=1)))
    assert settle(incomplete, market="kills").actual == 20


def test_count_an_official_default_just_once():
    default = scored(2, 0, maps=1).assign(number=2, forfeited_maps=1)
    assert settle(default).status == "void"
    unconfirmed(settle(default.assign(forfeited_maps=0)))
    unconfirmed(settle(default.assign(forfeited_maps=2)))
    long_series = scored(3, 2, maps=4).assign(forfeited_maps=1)
    long_series["number"] += 1
    assert settle(long_series).status == "void"


def test_unknown_or_inconsistent_series_score_is_not_a_completed_result():
    changing = scored(2, 0)
    changing.loc[0, "opponent_score"] = 1
    for s in (changing, scored(None, 2), scored(-1, 3), scored(13, 5),
              scored(12, 8, maps=1), scored(13, 13, maps=1)):
        unconfirmed(settle(s, maps="1"))


def test_a_missing_match_maps_row_cannot_look_like_a_shorter_series(db):
    from test_hs_scoreboard import MID, seed
    today = date.fromisoformat(seed(db)["date"])
    with db.con, db.con.cursor() as cur:
        cur.execute("""INSERT INTO map_headshots SELECT 81,matchid,playerid,k,5
                       FROM player_stats WHERE mapid=7 AND matchid=%s""", (MID,))
        cur.execute("DELETE FROM match_maps WHERE matchid=%s AND number=2", (MID,))
    stats = load_stats(db, today, today)
    assert set(stats.listed_maps) == {1} and set(stats.opponent_score) == {0, 2}
    assert set(stats.hs) == {5}
    offer = line(team="East", opponent="West", start_time=f"{today} 12:00", seen_at=f"{today} 10:00")
    now = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc) + pd.Timedelta(days=1)
    unconfirmed(grade(pd.DataFrame([offer]), stats, now=now).iloc[0])
