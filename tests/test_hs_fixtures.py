"""Cross-run schedule handoff, recovery and pre-match defaults."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from hltv_scraper import hs_fixtures as fixtures, pipeline
from hltv_scraper.models import Result, UpcomingMatch
from hltv_scraper.props.grade import grade
from hltv_scraper.sources import cito
from test_feed_hs import feed
from test_grade import STATS, prop

MID = 2398326
URL = f"https://www.hltv.org/matches/{MID}/a-vs-b"
A, B = "Iowa Stormboar", "Without a Roof"


def planned(db, hours=60):
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT date_trunc('minute',now())-make_interval(hours=>%s)", (hours,))
        dt = cur.fetchone()[0]
        cur.execute("""INSERT INTO prop_grades(book,line_id,start_time,team,opponent,market,status)
                     VALUES ('underdog','a',%s,%s,%s,'headshots','pending')""", (dt, A, B))
    return UpcomingMatch(MID,dt,A,B,"CROSSFIRE","bo3",0,False,URL)


def test_expired_live_match_enqueued_once_and_default_skipped(db, monkeypatch):
    m = planned(db)
    monkeypatch.setattr(pipeline, "scrape_upcoming", lambda _: [m])
    pipeline.refresh_upcoming(db,None)
    assert not fixtures.due(db)
    fixtures.remember(db,[replace(m,live=True,time=None)])
    db.save_upcoming([])
    assert fixtures.resume_live(db) == 0
    with db.con, db.con.cursor() as cur:
        cur.execute("UPDATE hs_fixtures SET live_at=now()-interval '1 hour'")
    assert fixtures.resume_live(db) == 1
    assert fixtures.resume_live(db) == 0
    assert db.pending()[0].url == URL
    assert fixtures.due(db)[0].start == m.time
    fixtures.mark_defaults(db,[Result(MID,A,0,B,1,"X",URL,"def")])
    assert not fixtures.due(db)[0].defaulted  # seen live


def test_selection_checks_time_teams_duplicates_live_and_url(db):
    m = planned(db)
    fixtures.remember(db,[replace(m,url="https://example.org/matches/2398326/a-vs-b")])
    assert not fixtures.due(db)
    fixtures.remember(db,[replace(m,team2="Other")])
    assert not fixtures.due(db)
    fixtures.remember(db,[replace(m,time=m.time+timedelta(minutes=1))])
    assert not fixtures.due(db)
    fixtures.remember(db,[m])
    assert [f.mid for f in fixtures.due(db)] == [MID]
    fixtures.remember(db,[replace(m,match_id=MID+1,url=URL.replace(str(MID),str(MID+1)))])
    assert not fixtures.due(db)


def example(f):
    key = f"cs2-match-{f.mid}"
    return dict(id=key, status="completed", startsAt=f.start.isoformat(), team1Name=A, team2Name=B,
                resultType="forfeit", isForfeit=True, team1Score=0, team2Score=1,
                maps=[dict(id=key+"-map-1",matchId=key,mapNumber=1,status="completed",resultType="forfeit",
                           isForfeit=True,forfeitStage="before_start",roundsPlayed=0,statsEligible=False,
                           playerStats=[],team1Score=None,team2Score=None)])


def test_book_full_label_matches_only_verified_zero_round_fixture_at_that_start(db):
    m = replace(planned(db, 7), team1="The Huns", team2="WXM")
    with db.con, db.con.cursor() as c:
        c.execute("UPDATE prop_grades SET team='Wept Xyloid Melancholy', opponent='The Huns'")
    fixtures.remember(db, [m])
    fixtures.mark_defaults(db, [Result(MID,"The Huns",0,"WXM",1,"X",URL,"def")])
    f, = fixtures.due(db)
    assert fixtures.confirm(db, f, dict(example(f),team1Name="The Huns",team2Name="WXM"))
    rows = pd.DataFrame([prop(str(i),"outccc","headshots",10.5,team="Wept Xyloid Melancholy",
                              opponent=op, start=(m.time.astimezone(timezone.utc)+timedelta(minutes=shift)).strftime("%Y-%m-%d %H:%M"),
                              seen="2025-01-01 00:00")
                         for i,(op,shift) in enumerate([("The Huns",0),("The Huns",1),("Other",0)])])
    def check(data):
        return grade(rows,data,now=m.time+timedelta(hours=6),
                     verified_defaults=fixtures.confirmed_walkovers(db)).set_index("line_id")
    outcomes = check(STATS)
    assert outcomes.loc["0","status"]=="void" and outcomes.loc["0","matchid"]==MID
    assert outcomes.actual.isna().all() and set(outcomes.loc[["1","2"],"status"])=={"pending"}
    assert check(STATS.assign(matchid=MID)).loc["0","status"]=="pending"
    fixtures.remember(db,[replace(m,match_id=MID+1,url=URL.replace(str(MID),str(MID+1)))])
    assert not fixtures.confirmed_walkovers(db)


@pytest.mark.parametrize("change", [
    {"roundsPlayed":1}, {"roundsPlayed":None}, {"playerStats":[{}]}, {"playerStats":None},
    {"matchId":"wrong"}, {"status":"live"}, {"forfeitStage":"during_map"}, {"statsEligible":True},
    {"isForfeit":False}, {"team1Score":3}, {"mapNumber":2}
])
def test_no_forfeit_on_partial_missing_or_unverified_play(change):
    f = fixtures.Fixture(MID,datetime.now(timezone.utc),A,B,URL,"Final","bo3",True)
    d = example(f)
    assert fixtures.preplay_default(f,d)
    assert not fixtures.preplay_default(replace(f,defaulted=False),d)
    assert not fixtures.preplay_default(f,dict(d,status="live"))
    assert not fixtures.preplay_default(f,dict(d,team2Name="Other"))
    assert not fixtures.preplay_default(f,dict(d,id="cs2-match-1"))
    d["maps"][0].update(change)
    assert not fixtures.preplay_default(f,d)


def test_verified_defaults_only_commit_once_and_cannot_override_play(db,monkeypatch,tmp_path):
    monkeypatch.chdir(tmp_path)
    m = planned(db)
    fixtures.remember(db,[m])
    r = Result(MID,A,1,B,0,"X",URL,"bo1")
    fixtures.mark_defaults(db,[r])
    f, = fixtures.due(db)
    assert not f.defaulted and not fixtures.confirm(db,f,example(f))
    monkeypatch.setattr(pipeline,"scrape_results_page",lambda *args:[replace(r,format="def")])
    assert pipeline.collect_results(None,None,set(),record_defaults=lambda rr:fixtures.mark_defaults(db,rr)) == []
    f, = fixtures.due(db)
    assert f.defaulted and not fixtures.confirmed_walkovers(db)
    client = cito.CitoClient("test")
    calls = []
    monkeypatch.setattr(client,"scoreboards",lambda mids:calls.append(mids) or {MID:example(f)})
    fixtures.recover_missing(db,True,client)
    assert not fixtures.confirmed_walkovers(db) and not db.get_state("hs:regrade")
    fixtures.recover_missing(db,False,client)
    stamp = db.get_state("hs:regrade")
    assert stamp and (tmp_path/"hs-updated").exists()
    fixtures.recover_missing(db,False,client)
    assert calls==[[MID],[MID]] and db.get_state("hs:regrade")==stamp
    defaults = fixtures.confirmed_walkovers(db)
    assert defaults == {f.key:MID}
    lines = pd.DataFrame([prop("a","Bench","headshots",3.5,team=A,opponent=B,
                        start=f.start.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M"),seen="2025-01-01 00:00")])
    assert grade(lines,STATS,now=f.start+timedelta(days=3),verified_defaults=defaults).iloc[0].status == "void"
    assert grade(lines,STATS,now=f.start+timedelta(hours=1),verified_defaults=defaults).iloc[0].status == "pending"
    assert grade(lines,STATS.assign(matchid=MID),now=f.start+timedelta(days=3),
                 verified_defaults=defaults).iloc[0].status == "no_match"
    fixtures.remember(db,[replace(m,time=m.time+timedelta(hours=1))])
    assert not fixtures.confirmed_walkovers(db)


def test_full_recovery_preserves_primary_while_late_fallback_returns(db,monkeypatch,tmp_path):
    d,rows=feed()
    monkeypatch.chdir(tmp_path)
    m = planned(db,4)
    fixtures.remember(db,[m])
    d["startsAt"]=m.time.isoformat()
    client=cito.CitoClient("test")
    monkeypatch.setattr(client,"scoreboards",lambda mids:{MID:d})
    fixtures.recover_missing(db,False,client)
    assert db.match_source(MID)=="cito"
    with db.con, db.con.cursor() as cur:
        cur.execute("SELECT count(*) FROM feed_map_hs WHERE matchid=%s", (MID,))
        assert cur.fetchone() == (20,)
    assert (tmp_path/"hs-updated").exists()
    assert not fixtures.due(db)
    primary=cito.to_match(d,rows)
    primary.event="real HLTV result"
    db.save_match(primary)
    db.save_match(cito.to_match(d,rows),source="cito")
    assert db.match_source(MID)=="hltv"
    assert db.table("match_overview").iloc[0].event=="real HLTV result"
    assert db.table("scrape_queue").iloc[0].status=="done"


def test_incomplete_api_only_queues_verified_primary_and_respects_allowance(db,monkeypatch):
    m=planned(db,4)
    fixtures.remember(db,[m])
    d,rows=feed()
    d["startsAt"]=m.time.isoformat()
    d["maps"][0]["playerStats"][0]["headshots"]=None
    client=cito.CitoClient("test")
    calls=[]
    monkeypatch.setattr(client,"scoreboards",lambda mids:calls.append(mids) or {MID:d})
    client.monthly_remaining=client.reserve
    fixtures.recover_missing(db,False,client)
    assert not calls and not db.pending()
    client.monthly_remaining=client.reserve+1
    fixtures.recover_missing(db,False,client)
    fixtures.recover_missing(db,False,client)
    assert len(calls)==1 and db.pending()[0].match_id==MID
    assert db.match_source(MID) is None
