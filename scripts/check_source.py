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

run("excess", """WITH stray AS (SELECT h.matchid,h.mapstatsid,count(*) AS players,min(mo.date) AS day FROM map_headshots h LEFT JOIN match_maps mm ON mm.matchid=h.matchid AND mm.mapstatsid=h.mapstatsid JOIN match_overview mo ON mo.matchid=h.matchid WHERE mm.matchid IS NULL GROUP BY 1,2)
 SELECT count(*),sum(players),min(day),max(day),count(*) FILTER(WHERE day>=current_date-60),count(*) FILTER(WHERE NOT EXISTS(SELECT FROM match_maps k WHERE k.matchid=stray.matchid)),count(*) filter(WHERE mapstatsid<0) from stray""")
run("source", """SELECT source,count(*),min(date),max(date),count(*) FILTER(WHERE NOT EXISTS(SELECT 1 FROM match_maps mm WHERE mm.matchid=mo.matchid)) FROM match_overview mo GROUP BY source""")
run("strays", """SELECT h.matchid,h.mapstatsid,count(*),max(mo.date),min(mo.source) FROM map_headshots h LEFT JOIN match_maps mm ON mm.matchid=h.matchid AND mm.mapstatsid=h.mapstatsid JOIN match_overview mo ON mo.matchid=h.matchid WHERE mm.matchid IS NULL GROUP BY 1,2 ORDER BY max(mo.date) DESC LIMIT 5""")
run("orphaned", """SELECT count(*) FROM match_maps WHERE mapstatsid IS NULL""")
run("count", """SELECT count(*),count(*) filter(where complete),count(*) filter(where not complete) FROM (SELECT mm.matchid,mm.number,mm.mapstatsid, count(ps.playerid) AS players,
       count(ps.playerid)>0 AND bool_and(CASE WHEN h.playerid IS NOT NULL THEN
             (ps.k=h.k AND h.hs BETWEEN 0 AND ps.k) IS TRUE ELSE (f.hs BETWEEN 0 AND ps.k) IS TRUE END) AS complete
FROM match_maps mm
LEFT JOIN player_stats ps ON ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
LEFT JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.matchid=mm.matchid AND h.playerid=ps.playerid
LEFT JOIN feed_map_hs f ON f.matchid=mm.matchid AND f.number=mm.number AND f.mapid=mm.mapid
     AND f.playerid=ps.playerid AND f.teamid=ps.teamid AND f.k=ps.k
WHERE mm.mapstatsid IS NOT NULL GROUP BY 1,2,3) q""")
run("overdue", """SELECT count(*) filter (WHERE start_time>=current_date-14),count(*) filter (WHERE start_time<current_date-14),max(start_time) FROM prop_grades WHERE market='headshots' AND status in ('no_match','pending') AND start_time<now()-interval '6 hours'""")
run("urls", """select m.number, m.url, s.attempts from match_maps m left join mapstats_page_status s on s.mapstatsid=m.mapstatsid and s.kind='overview' where m.matchid in (2401424,2401425)""")

