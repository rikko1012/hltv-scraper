import os,psycopg2
con=psycopg2.connect(os.environ['DSN'])
con.set_session(readonly=True,autocommit=True)
cur=con.cursor()
cur.execute("SET statement_timeout = 12000")
cur.execute("""select q.matchid,q.team1,q.team2,q.found_at::date,t.name,array_agg(distinct p.name),array_agg(distinct ps.playerid)
from scrape_queue q join player_stats ps using(matchid) join teams t using(teamid) join players p using(playerid)
where q.matchid in (2399418,2399421,2399423,2400266,2400354,2400358,2400368,2400414,2400687,2401123,2401136) and ps.sideid=0 and ps.mapid<>0 group by 1,2,3,4,5 order by 1,5""")
for r in cur.fetchall(): print('READ',*r)
