HS="SELECT count(*), min(t.seen) FROM (\n  SELECT mm.matchid, mm.mapid, mm.number, mm.mapstatsid,\n         COALESCE(rp.earliest_known_at, rp.fetched_at, sq.found_at, mo.date::timestamptz) AS seen\n  FROM match_maps mm JOIN match_overview mo ON mo.matchid=mm.matchid\n  LEFT JOIN raw_pages rp ON rp.matchid = mm.matchid\n  LEFT JOIN scrape_queue sq ON sq.matchid = mm.matchid\n  WHERE mm.mapstatsid IS NOT NULL OR mo.source='cito' ORDER BY mm.matchid DESC LIMIT 2000) t\nWHERE t.seen < now() - interval '24 hours'\n  AND NOT (SELECT count(*) > 0 AND bool_and(\n             CASE WHEN h.playerid IS NOT NULL THEN h.k=ps.k AND h.hs BETWEEN 0 AND ps.k\n                  ELSE f.hs IS NOT NULL END IS TRUE)\n           FROM player_stats ps\n           LEFT JOIN map_headshots h ON h.mapstatsid=t.mapstatsid AND h.matchid=t.matchid AND h.playerid=ps.playerid\n           LEFT JOIN feed_map_hs f ON f.matchid=t.matchid AND f.mapid=t.mapid AND f.number=t.number\n             AND f.playerid=ps.playerid AND f.teamid=ps.teamid AND f.k=ps.k AND f.hs BETWEEN 0 AND ps.k\n           WHERE ps.matchid=t.matchid AND ps.mapid=t.mapid AND ps.sideid=0)"
SERIES='\nSELECT mo.matchid, mo.date, mm.number, mp.name, ps.k, coalesce(h.hs,f.hs), own.score, opp.score, t2.name, t.name, mo.lan, t2.teamid,\n       (SELECT count(*) FROM map_rounds rr WHERE rr.mapstatsid = mm.mapstatsid),\n       mo.source, CASE WHEN h.hs IS NULL THEN f.source END\nFROM match_maps mm\nJOIN match_overview mo USING (matchid)\nJOIN maps mp ON mp.mapid = mm.mapid\nJOIN player_stats ps ON ps.matchid = mm.matchid AND ps.mapid = mm.mapid AND ps.sideid = 0\nJOIN teams t ON t.teamid = ps.teamid\nJOIN matches own ON own.matchid = mm.matchid AND own.teamid = ps.teamid AND own.mapid = mm.mapid AND own.sideid = 0\nJOIN matches opp ON opp.matchid = mm.matchid AND opp.teamid <> ps.teamid AND opp.mapid = mm.mapid AND opp.sideid = 0\nJOIN teams t2 ON t2.teamid = opp.teamid\nLEFT JOIN map_headshots h ON h.mapstatsid = mm.mapstatsid AND h.playerid = ps.playerid AND h.matchid = mm.matchid\nLEFT JOIN feed_map_hs f ON f.matchid=mm.matchid AND f.number=mm.number AND f.mapid=mm.mapid\n                    AND f.playerid=ps.playerid AND f.teamid=ps.teamid AND f.k=ps.k AND f.hs BETWEEN 0 AND ps.k\nWHERE ps.playerid = ANY(%(ids)s) AND mm.number <= 3 AND mo.date >= %(since)s \nORDER BY mo.date DESC, mo.matchid DESC, mm.number\n'
import os,psycopg2,time
con=psycopg2.connect(os.environ['DSN'])
con.set_session(readonly=True,autocommit=True)
cur=con.cursor()
cur.execute("SET statement_timeout = 2000")
for _ in range(2):
 t=time.perf_counter()
 cur.execute(HS)
 print('WATERMARK',cur.fetchall(),round((time.perf_counter()-t)*1000),'ms')
cur.execute(SERIES,{'ids':[25807],'since':'2026-10-01'})
data=cur.fetchall()
print('SERIES',len(data),'HS',sum(r[5] is not None for r in data),'partial',[(r[0],r[2],r[12],r[6],r[7]) for r in data if r[12] and r[6]+r[7]>r[12]])
cur.execute("select mo.matchid,mo.date,mo.event,t.name,ps.teamid,p.name,ps.playerid from match_overview mo join player_stats ps using(matchid) join players p using(playerid) join teams t using(teamid) where mo.matchid in (2401039,2400696,2401418) and ps.mapid=0 and ps.sideid=0 order by 1,4")
for row in cur: print("TEAM",*row)
cur.execute("select q.matchid, q.status,q.found_at from scrape_queue q where q.matchid in (2401039,2400696,2401418)")
print("FOUND",cur.fetchall())
cur.execute("select p.playerid,p.name,t.name,max(mo.date) from player_stats ps join match_overview mo using(matchid) join players p using(playerid) join teams t using(teamid) where lower(p.name) in ('aliot','riskyb0b','ayuki','ayukiii','masval','masval','oontoma','shine') and mo.date>='2026-10-01' group by 1,2,3")
print("ALIAS",cur.fetchall())
