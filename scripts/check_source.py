import os, time, psycopg2
from hltv_scraper.hs_recovery import GAPS
c=psycopg2.connect(os.environ['DSN'])
c.set_session(readonly=True,autocommit=True)
cur=c.cursor()
cur.execute('SET statement_timeout = 12000')
def run(name,sql):
    t=time.monotonic()
    cur.execute(sql)
    print("VERIFY", name, round(time.monotonic()-t,3),cur.fetchall(),flush=True)

from datetime import datetime, timezone
from hltv_scraper.db import Database
from hltv_scraper import hs_fixtures as h
from hltv_scraper.models import UpcomingMatch,Result
from hltv_scraper.sources.cito import CitoClient
from hltv_scraper.hs_recovery import GAPS
from psycopg2.extras import execute_values
import os,re,gzip
cur.execute("""SELECT matchid,time,team1,team2,event,format,stars,live,url,title FROM upcoming_matches""")
up=[UpcomingMatch(*row) for row in cur.fetchall()]
test=Database({"dsn":"host=127.0.0.1 port=5432 dbname=trial user=postgres password=postgres"},waits=())
test.init_schema()
h.remember(test,up)
with test.con,test.con.cursor() as t:
    t.execute("SELECT matchid,starts,team1,team2 FROM hs_fixtures WHERE matchid=2401259")
    mid,at,a,b=t.fetchone()
    cur.execute("SELECT book,team,opponent FROM prop_grades WHERE market='headshots' AND start_time=%s", (at,))
    import collections
    print("VERIFY next",mid,at,collections.Counter(x for x,y,z in cur.fetchall() if h.pair(y,z)==h.pair(a,b)))
cur.execute("""SELECT m.matchid,m.date,mm.number,ps.teamid,t.name,string_agg(p.name||'='||ps.playerid::text,',' order by p.name) FROM match_overview m
left join match_maps mm using(matchid) left join player_stats ps on ps.matchid=m.matchid and ps.mapid=mm.mapid and ps.sideid=0
left join teams t on t.teamid=ps.teamid left join players p on p.playerid=ps.playerid
where m.matchid in (2400291,2400469,2399932,2399523,2400360)
group by 1,2,3,4,5 order by 1,3,4""")
for r in cur.fetchall():print("DETAIL lineup",r)
cur.execute("""select matchid,html_gz from raw_pages where matchid in (2399932,2399934,2399523,2400469,2400291,2401124,2400360)""")
from bs4 import BeautifulSoup
for i,b in cur.fetchall():
    page=BeautifulSoup(gzip.decompress(bytes(b)),"html.parser")
    dt=page.select_one('.date[data-unix],.time[data-unix]')
    print("DETAIL pg", i,datetime.fromtimestamp(int(dt['data-unix'])/1000,timezone.utc) if dt else None, " ".join(s.get_text(' ',strip=True) for s in page.select('.preformatted-text'))[:210])
client=CitoClient.from_env(reserve=80)
feed=client.scoreboards([2401112,2400961])
print("VERIFY credits",client.monthly_remaining)
for mid,d in feed.items():
    dt=datetime.fromisoformat(d['startsAt'].replace("Z","+00:00"))
    if mid==2400961:dt=datetime(2026,12,3,22,tzinfo=timezone.utc)
    m=UpcomingMatch(mid,dt,d['team1Name'],d['team2Name'],d.get("eventName"),"bo3",0,False,f"https://www.hltv.org/matches/{mid}/trial")
    h.remember(test,[m])
    if mid==2400961:
        h.mark_defaults(test,[Result(mid,m.team1,0,m.team2,1,m.event,m.url,"def")])
    with test.con,test.con.cursor() as t:
        t.execute("""INSERT INTO prop_grades(book,line_id,start_time,team,opponent,market,status) VALUES ('testing',%s,%s,%s,%s,'headshots','pending')""",(str(mid),dt,m.team1,m.team2))
calls=[]
client.scoreboards=lambda ids:calls.append(ids) or feed
h.recover_missing(test,False,client)
h.recover_missing(test,False,client)
assert len(calls)==1
with test.con,test.con.cursor() as t:
    t.execute("""SELECT number,playerid,k,hs FROM feed_map_hs WHERE matchid=2401112""")
    actual=set(t.fetchall())
    cur.execute("""SELECT mm.number,h.playerid,h.k,h.hs FROM map_headshots h JOIN match_maps mm USING(matchid,mapstatsid) WHERE h.matchid=2401112""")
    expected=set(cur.fetchall())
    print("VERIFY hosted",len(actual),len(expected),len(actual^expected),len(calls))
    assert len(expected)==30 and actual==expected
assert set(h.confirmed_walkovers(test).values())=={2400961}
print("PASS preplay default and full match with verified headshots, duplicate run skipped")

