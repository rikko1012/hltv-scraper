import os,psycopg2
con=psycopg2.connect(os.environ['DSN'])
con.set_session(readonly=True,autocommit=True)
cur=con.cursor()
cur.execute("SET statement_timeout = 12000")
for sql in [
"""select q.matchid,q.team1,q.team2,q.score1,q.score2,q.status,q.found_at::date,mo.date
 from scrape_queue q left join match_overview mo using(matchid)
 where q.found_at>='2026-12-08' and lower(team1||' vs '||team2) ~ '(xmeta|velqor|zotix|m80|nice try|acend)' order by found_at desc limit 55""",
"""select mo.date,mo.matchid,t.name,array_agg(distinct p.name),array_agg(distinct mm.number)
 from match_overview mo join player_stats ps using(matchid) join players p using(playerid) join teams t using(teamid)
 left join match_maps mm using(matchid,mapid)
 where mo.date>='2026-12-09' and mo.date<='2026-12-18' and ps.sideid=0 and ps.mapid<>0 and
 (lower(t.name) ~ '(xmeta|velqor|zotix|m80|nice try|acend)' or lower(p.name) in ('s1n','slaxz-','zogen','sstinix','h1te','sm3t','jba','swisher'))
 group by 1,2,3 order by 1 desc""",
"""select start_time::date,team,opponent,market,status,matchid,count(*) from prop_grades where start_time>='2026-12-09' and start_time <'2026-12-19' and lower(team||' vs '||opponent)~'(xmeta.*velqor|velqor.*xmeta|zotix.*m80|m80.*zotix|nice try.*acend|acend.*nice try)' group by 1,2,3,4,5,6""",
"""select mo.source, count(*) filter (where mm.mapstatsid is null),count(*) from match_overview mo join match_maps mm using(matchid) where mo.date>=current_date-21 group by mo.source"""]:
    try:
        cur.execute(sql)
        for r in cur.fetchall():print('READ',*r)
    except psycopg2.Error as e: print('QUERY',e.pgcode)
