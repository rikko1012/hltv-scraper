"""The November WW offer has a specific, independently verified roster transition."""
from datetime import date

import pandas as pd
import pytest

from hltv_scraper.props.grade import grade
from test_hs_grade_safety import NOW, line


ADDED = {"kelien", "strogo", "m3wsu", "tried", "riil3"}


def fixture():
    core = [(20252, "kind0"), (20253, "dragon"), (20813, "vldn"), (21302, "cjoffo")]
    baks = [(17508, "glowiing"), (19882, "norwi"), (22039, "danistzz"), (24316, "whisper"), (25509, "turbo")]
    ww = [(19703, "ryujin"), (21690, "strogo"), (23048, "kelien"), (23682, "m3wsu"), (23927, "tried")]
    stats = []
    for mid, day, teams in (
        (2400246, 13, [(13573, "ex-Zero Tenacity", core + [(22728, "riil3")]), (11699, "BAKS", baks)]),
        (2400160, 14, [(14147, "Hype Tech", core + [(21783, "brutmonster")]), (12967, "WW", ww)]),
    ):
        count = 3 if day == 13 else 2
        for side, (tid, name, members) in enumerate(teams):
            other, opponent, _ = teams[1-side]
            for n in range(1, count + 1):
                for pid, nick in members:
                    stats.append(dict(matchid=mid, date=date(2026, 11, day), teamid=tid, team=name,
                                      opponentid=other, opponent=opponent, playerid=pid, player=nick, number=n,
                                      listed_maps=count, forfeited_maps=0, opponent_score=2 if side else count-2,
                                      k_page=12, k_stats=12, hs=5 + n))
    offers = []
    for label, other, names in (
        ("ex-Zero Tenacity", "WW Team", ["cjoffo", "dragon", "vldn", "riil3"]),
        ("WW Team", "ex-Zero Tenacity", ["kelien", "strogo", "m3wsu", "tried"]),
    ):
        for player in names:
            offers.append(line(line_id=player, player=player, team=label, opponent=other,
                               seen_at="2026-11-14 17:40", start_time="2026-11-14 18:00"))
    return pd.DataFrame(offers), pd.DataFrame(stats)


def unresolved(offers, stats):
    result = grade(offers, stats, now=NOW)
    affected = result[result.player.isin(ADDED)]
    assert len(affected) and set(affected.status) == {"no_match"}
    assert affected.actual.isna().all() and affected.matchid.isna().all()


def test_transferred_roster_is_bound_to_the_target_game():
    offers, stats = fixture()
    for s in [stats, stats.sample(frac=1, random_state=7)]:
        result = grade(offers, s, now=NOW)
        assert len(result) == 8 and set(result.matchid) == {2400160}
        assert result[result.status == "void"].player.tolist() == ["riil3"]
        played = result[result.status == "graded"]
        assert len(played) == 7 and set(played.map_values) == {"6+7"}
        assert result[result.player == "riil3"].actual.isna().all()


def test_a_changed_or_incomplete_map_on_either_date_cannot_prove_transfer_or_absence():
    offers, stats = fixture()
    replacement = stats.copy()
    replacement.loc[replacement.playerid == 21783, ["playerid", "player"]] = [22728, "riil3"]
    for bad in (stats[stats.matchid == 2400160], stats[stats.matchid == 2400246],
                stats.drop(0), stats.drop(49), stats.replace({"playerid": {20252: 888}}),
                stats.replace({"playerid": {22728: 222}}), replacement,
                stats.replace({"matchid": {2400160: 333}}),
                stats.replace({"teamid": {14147: 555}, "opponentid": {14147: 555}})):
        unresolved(offers, bad)
    for index in (0, 49):
        missing = stats.copy()
        missing.loc[index, "hs"] = None
        unresolved(offers, missing)


@pytest.mark.parametrize("changed", [
    dict(book="prizepicks"), dict(maps="1"), dict(market="kills"),
    dict(start_time="2026-11-14 18:01"), dict(start_time="2026-11-14 18:30"),
    dict(seen_at="2026-11-14 18:00"),
])
def test_transfer_cannot_be_reused_on_a_different_offer(changed):
    offers, stats = fixture()
    unresolved(offers.assign(**changed), stats)


def test_both_pregame_rosters_must_be_confirmed():
    offers, stats = fixture()
    for omitted in (0, 7):
        unresolved(offers.drop(omitted), stats)
        late = offers.copy()
        late.loc[omitted, "seen_at"] = "2026-11-14 18:01"
        unresolved(late, stats)
