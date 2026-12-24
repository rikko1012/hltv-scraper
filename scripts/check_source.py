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
run("age", """SELECT status, count(*),count(matchid),max(start_time),max(updated_at) FROM prop_grades WHERE market='headshots'
 AND start_time<=now()-interval '6 hours' GROUP BY 1""")
run("offers", """SELECT count(*) FILTER(where status='graded'),count(*) FILTER(where status='void'),count(*) FILTER(where status='pending'),count(*) FILTER(where status='no_match'),count(*)
FROM prop_grades WHERE market='headshots' AND matchid IN (2401112,2401418,2401425,2401111,2401113,2401114,2401412,2401417,2401424,2401413)""")
run("GAPS", "select count(*) from ("+GAPS+") g")
run("receipts","""SELECT count(*) FROM scraper_state where key like 'verified-hs:%'""")
run("table", """SELECT count(*) AS expected_links, count(*) filter(where not has_table_privilege(r.oid,'public.feed_map_hs','SELECT')) AS missing
 FROM pg_roles r WHERE r.rolcanlogin AND has_table_privilege(r.oid,'public.map_headshots','SELECT')
 AND has_table_privilege(r.oid,'public.raw_pages','SELECT') AND has_table_privilege(r.oid,'public.player_stats','SELECT')""")
run("archive", """SELECT count(*),count(*) filter(where ps.n>0 AND ps.ok), count(*) filter(where ps.n<>10),
count(*) filter(where pg.mapstatsid is null),count(*) filter(where exists (select 1 from scraper_state s where s.key='verified-hs:'||mm.mapstatsid))
FROM match_maps mm JOIN match_overview mo USING(matchid)
LEFT JOIN mapstats_pages pg ON pg.kind='overview' AND pg.mapstatsid=mm.mapstatsid AND pg.matchid=mm.matchid
LEFT JOIN LATERAL (select count(*) AS n, bool_and((h.k=ps.k AND h.hs between 0 and ps.k) is true) AS ok
 from player_stats ps left join map_headshots h on h.mapstatsid=mm.mapstatsid and h.playerid=ps.playerid and h.matchid=mm.matchid
 where ps.matchid=mm.matchid and ps.mapid=mm.mapid and ps.sideid=0) ps ON true
WHERE mo.date>=current_date-21 AND mm.mapstatsid is not null""")
run("rosters", """WITH permap AS (SELECT mm.mapstatsid,mm.matchid,mm.mapid,count(*) AS players, count(h.hs) AS counts,
count(*) FILTER(where h.k<>ps.k OR h.hs<0 OR h.hs>ps.k) AS conflict
FROM match_maps mm JOIN player_stats ps USING(matchid,mapid)
LEFT JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.matchid=mm.matchid AND h.playerid=ps.playerid
WHERE mm.mapstatsid IS NOT NULL AND ps.sideid=0 GROUP BY 1,2,3)
SELECT count(*),count(*) filter(where counts<players),count(*) filter(where conflict>0),count(*) filter(where players<>10) FROM permap""")
run("queue","""SELECT status,count(*),max(found_at) FROM scrape_queue WHERE found_at>now()-interval '21 days' AND status<>'done' GROUP BY 1""")
run("games","""SELECT matchid,team1,team2,time,live FROM upcoming_matches WHERE time>now()-interval '2 hours' ORDER BY time LIMIT 5""")
run("hist","""SELECT date_trunc('week',start_time)::date, count(*),count(*) filter(where status='no_match') FROM prop_grades WHERE market='headshots' AND start_time<now()-interval '48 hours' GROUP BY 1 ORDER BY 1 DESC LIMIT 10""")
