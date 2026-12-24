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
run("overdue", """SELECT count(*) filter (WHERE start_time>=current_date-14),count(*) filter (WHERE start_time<current_date-14),max(start_time) FROM prop_grades WHERE market='headshots' AND status in ('no_match','pending') AND start_time<now()-interval '6 hours'""")
run("urls", """select m.number, m.url, s.attempts from match_maps m left join mapstats_page_status s on s.mapstatsid=m.mapstatsid and s.kind='overview' where m.matchid in (2401424,2401425)""")

run("attached", """SELECT count(*) FROM match_maps mm WHERE mm.mapstatsid IS NOT NULL AND EXISTS(SELECT FROM map_headshots h WHERE h.mapstatsid=mm.mapstatsid AND h.matchid=mm.matchid)""")
run("single", """SELECT m.matchid,m.date, (select count(*) from player_stats ps where ps.matchid=m.matchid) from match_overview m where not exists(select from match_maps mm where mm.matchid=m.matchid)""")
run("primer", """SELECT count(*) FROM match_maps mm join match_overview mo USING(matchid) WHERE mo.date>=current_date-21 AND mm.mapstatsid IS NOT NULL AND (NOT EXISTS (SELECT FROM player_stats ps WHERE ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0)
    OR EXISTS (
      SELECT FROM player_stats ps
      LEFT JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.matchid=ps.matchid AND h.playerid=ps.playerid
      WHERE ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
        AND CASE WHEN h.playerid IS NOT NULL THEN (h.k=ps.k AND h.hs BETWEEN 0 AND ps.k) IS NOT TRUE
                 ELSE NOT EXISTS (SELECT FROM feed_map_hs f WHERE f.matchid=ps.matchid AND f.number=mm.number
                      AND f.mapid=ps.mapid AND f.playerid=ps.playerid AND f.teamid=ps.teamid AND f.k=ps.k
                      AND f.hs BETWEEN 0 AND ps.k) END))""")
for name,sql in [('correlated', """SELECT count(*) FROM match_maps mm WHERE mm.mapstatsid IS NOT NULL AND (NOT EXISTS (SELECT FROM player_stats ps WHERE ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0)
    OR EXISTS (
      SELECT FROM player_stats ps
      LEFT JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.matchid=ps.matchid AND h.playerid=ps.playerid
      WHERE ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
        AND CASE WHEN h.playerid IS NOT NULL THEN (h.k=ps.k AND h.hs BETWEEN 0 AND ps.k) IS NOT TRUE
                 ELSE NOT EXISTS (SELECT FROM feed_map_hs f WHERE f.matchid=ps.matchid AND f.number=mm.number
                      AND f.mapid=ps.mapid AND f.playerid=ps.playerid AND f.teamid=ps.teamid AND f.k=ps.k
                      AND f.hs BETWEEN 0 AND ps.k) END))"""),('aggregate',"""SELECT count(*),count(*) filter(where complete) FROM (SELECT mm.matchid,mm.number,mm.mapstatsid, count(ps.playerid) AS players,
       count(ps.playerid)>0 AND bool_and(CASE WHEN h.playerid IS NOT NULL THEN
             (ps.k=h.k AND h.hs BETWEEN 0 AND ps.k) IS TRUE ELSE EXISTS (SELECT FROM feed_map_hs f WHERE f.matchid=mm.matchid AND f.number=mm.number AND f.mapid=mm.mapid AND f.playerid=ps.playerid AND f.teamid=ps.teamid AND f.k=ps.k AND f.hs BETWEEN 0 AND ps.k) END) AS complete
FROM match_maps mm
JOIN player_stats ps ON ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
LEFT JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.matchid=mm.matchid AND h.playerid=ps.playerid
WHERE mm.mapstatsid IS NOT NULL GROUP BY 1,2,3) q""")]:
    try:run(name,sql)
    except psycopg2.errors.QueryCanceled: print("VERIFY skip slow",name)

