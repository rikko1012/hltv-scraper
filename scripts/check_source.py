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

run("next","""select matchid,time AT TIME ZONE 'utc',team1,team2,format,url from upcoming_matches order by time limit 3""")
run("opening","""select start_time AT TIME ZONE 'utc',team,opponent,count(*) from prop_grades where market='headshots' and status='pending' and start_time<now()+interval '11 hours' group by 1,2,3 order by 1""")
run("lookup","""select mo.matchid,mo.date,mm.number,s.teamid,t.name,string_agg(p.name,',' order by p.name)
 from match_overview mo join match_maps mm using(matchid) join player_stats s on s.matchid=mo.matchid and s.mapid=mm.mapid and s.sideid=0
 join players p on p.playerid=s.playerid join teams t on t.teamid=s.teamid where mo.matchid in (2400360,2401124,2400469,2399934)
 group by 1,2,3,4,5 order by 1,3,4""")
run("check-old","""select matchid,event,date from match_overview where matchid in (2399178,2399177,2399183,2399188,2398405,2398408,2399569,2399577,2399331,2399911,2399115,2399889,2400173,2400289,2400125,2400129,2400291,2400439,2400387,2400333,2400104,2400337,2400341,2400247,2400342,2400111,2400469,2400428,2400259,2400634,2400641)""")
run("stored-pairs","""select distinct mo.date,mo.matchid,t.name,o.name from match_overview mo join matches s using(matchid)
 join teams t using(teamid) join matches r on r.matchid=s.matchid and s.mapid=r.mapid and r.teamid<>s.teamid join teams o on o.teamid=r.teamid
 where s.mapid=0 and (mo.date='2026-10-12' and t.teamid=8947 or mo.date='2026-10-30' and t.name='BASEMENT BOYS'
 or mo.date='2026-11-14' and t.name in ('ex-Zero Tenacity','WW') or mo.date='2026-10-23' and t.name in ('Isurus','Hacha'))""")
run("fixture-queues","""select matchid,status,attempts,format from scrape_queue where matchid in (2400469,2399183,2400289,2400291,2398405,2401259)""")
run("budget","""select key,value from scraper_state where key='hs-api-budget:2026-12'""")
run("stats","""select count(*),count(*) filter(where source='cito') from match_overview""")
from hltv_scraper.sources.cito import CitoClient
client=CitoClient.from_env(reserve=80)
if client and client.has_budget:
    for mid,d in client.scoreboards([2400961,2401021,2401259]).items():
        print('SAMPLE',mid,{k:d.get(k) for k in ('team1Name','team2Name','status','team1Score','team2Score','bestOf','startsAt','resultType','isForfeit')})
        for m in d.get('maps') or []:
            print('SAMPLE',mid,{k:m[k] for k in ('mapNumber','id','matchId','status','resultType','isForfeit','forfeitStage','roundsPlayed','team1Score','team2Score','statsEligible') if k in m},type(m.get('playerStats')),len(m.get('playerStats') or []))
    print("CHECK",client.monthly_remaining)

