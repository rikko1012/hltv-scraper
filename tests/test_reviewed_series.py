"""Check the boundaries of reviewed HLTV series without inferring results from silence."""
from datetime import datetime, timedelta, timezone

import pandas as pd

from hltv_scraper.props.confirmed import WALKOVERS, utc
from hltv_scraper.props.grade import grade
from test_grade import STATS, _both_sides, prop

AFTER = datetime(2027, 1, 1, tzinfo=timezone.utc)


def test_reviewed_defaults_are_exact_exclude_partial_and_later_meetings():
    rows = []
    for (start, a, b), mid in WALKOVERS.items():
        assert a < b
        for delta in (0, 1):
            dt = start + timedelta(minutes=delta)
            rows.append(prop(f"{mid}.{start}.{a}.{b}.{delta}", "Listed", "headshots", 10.5,
                             team=b, opponent=a, start=str(dt)[:16], seen="2026-09-12 10:15"))
    for a,b,dt in [("Isurus","Hacha","2026-10-23 22:00"),("LP","METANOIA Wolves","2026-10-07 21:00")]:
        rows.append(prop(f"{a} deferred", "Listed","headshots",10.5,team=a,opponent=b,
                         start=dt, seen="2026-09-12 10:15"))
    # Keep each reviewed offer even if the clock on the same book normally moves.
    for row in rows:
        row["player"] = "Listed" + row["line_id"]
    results = grade(pd.DataFrame(rows),STATS,now=AFTER)
    assert len(results) == 2 * len(WALKOVERS) + 2
    for r in results.itertuples():
        if r.line_id.endswith(".0"):
            assert r.status=="void" and r.matchid==int(r.line_id.split(".")[0])
        else:
            assert r.status=="no_match" and pd.isna(r.matchid)
        assert pd.isna(r.actual) and not r.result


def test_exact_utc_both_ids_and_roster_required_double_header():
    h,s = _both_sides("BASEMENT BOYS","Teletubisie","BASEMENT BOYS","Toobisie")
    h = h.iloc[:1].assign(start_time="2026-10-30 09:00",maps="1")
    s = s[s.number==1].copy().assign(date=utc("10-30 09:00").date(),matchid=2399932)
    s["teamid"]=s.team.map({"BASEMENT BOYS":13181,"Toobisie":13993})
    later=s.assign(matchid=2399934,hs=13)
    def check(h,s):
        return grade(h,s,now=AFTER).iloc[0]
    r=check(h,pd.concat([later,s],ignore_index=True))
    assert r.actual==7 and r.matchid==2399932
    assert check(h,later).status=="no_match"
    assert check(h,s.iloc[:-1]).status=="no_match"
    assert check(h,s.replace({"teamid":{13993:11111}})).status=="no_match"
    assert check(h.assign(start_time="2026-10-30 09:01"),s).status=="no_match"
    assert check(h.assign(seen_at="2026-10-30 09:01"),s).status=="no_match"
    assert check(h.assign(player="Never verified"),s).status=="no_match"


def test_mid_map_change_does_not_void_a_teammate_or_settle_a_nonparticipant():
    h,s=_both_sides("Team Nemesis","BET-M 33","Nemesis","33")
    h=h.iloc[:1].assign(start_time="2026-11-20 09:00")
    s=s.assign(date=utc("11-20 09:00").date(),matchid=2400360)
    s["teamid"]=s.team.map({"Nemesis":13355,"33":13297})
    pids={1:20709,2:22536,3:23047,4:18670,5:22930}
    s["playerid"]=s.playerid.replace(pids)
    sub=s.iloc[:1].assign(playerid=25424,player="heis999")
    s=pd.concat([s,sub],ignore_index=True)
    assert grade(h,s,now=AFTER).iloc[0].actual==14
    for name in ("notineki", "heis999"):
        r=grade(h.assign(player=name),s,now=AFTER).iloc[0]
        assert r.status=="void" and pd.isna(r.actual)
    assert grade(h,s.replace({"playerid":{25424:25425}}),now=AFTER).iloc[0].status=="no_match"
