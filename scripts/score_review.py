import psycopg2,os, time
from hltv_scraper.sources.cito import CitoClient, CitoError
con=psycopg2.connect(os.environ['HLTV_DB_DSN'],connect_timeout=15)
con.set_session(readonly=True)
with con,con.cursor() as c:
 c.execute("""SELECT mapstatsid, count(*), sum(hs) FROM map_headshots WHERE mapstatsid BETWEEN 246999 AND 247016 GROUP BY 1 ORDER BY 1""")
 print("CHECK result",c.fetchall())
 c.execute("""SELECT matchid,starts,team1,team2,live_at,default_at,checked_at,confirmed FROM hs_fixtures WHERE matchid=2401262 OR starts::date='2026-12-25'""")
 for r in c.fetchall():print("CHECK fixture",r)
 c.execute("""SELECT matchid,start_time,status,count(*) FROM prop_grades WHERE market='headshots' AND start_time>='2026-12-25' GROUP BY 1,2,3 ORDER BY 2""")
 print("CHECK offers",c.fetchall()[:12])
 c.execute("""SELECT column_name FROM information_schema.columns WHERE table_name='player_stats' ORDER BY ordinal_position""")
 print("CHECK columns",[x[0] for x in c.fetchall()])
 c.execute("""SELECT key, left(value,180),updated_at FROM scraper_state WHERE key LIKE '%refus%' OR key LIKE '%overview%' OR key LIKE 'hs:regrade' LIMIT 10""")
 for row in c.fetchall():print("CHECK state",row)
client=CitoClient.from_env(reserve=80)
batch=client.scoreboards([2401259,2401261,2401406,2401407,2401262])
print("CHECK budget",client.monthly_remaining)
for mid,detail in batch.items():
 print('CHECK match',mid,detail['status'],detail.get('startsAt'),detail.get('team1Name'),detail.get('team2Name'),detail.get('resultType'),detail.get('isForfeit'),str(detail.get('availableSubresources'))[:260],str(detail.get('dataAvailability'))[:260])
 for m in detail.get('maps',[]):
  ps=m.get('playerStats') or []
  print("CHECK map",mid,m['mapNumber'],m.get('roundsPlayed'),m.get('forfeitStage'),len(ps),sum(type(p.get('headshots')) is int for p in ps),str(m.get('dataAvailability'))[:240],str(m.get("unavailableReason"))[:110])
  if mid==2401259 and ps:
   print("CHECK example",str({k:v for k,v in ps[0].items() if k in ('source','player','playerId','playerName','ctKills','tKills','kills','deaths','assists','headshots')})[:1000])
   print("CHECK Steam",[(p['playerName'],p['kills'],p['headshots'],p['deaths'],p['assists'],p.get('ctKills'),p.get('tKills')) for p in ps])
  if mid==2401406 and ps:
   print("CHECK nohs",m['mapNumber'],[(p['playerName'],p['kills'],p.get('headshotPercent'),p.get('source')) for p in ps[:2]],str(ps[0].get('dataAvailability'))[:200])
for mid in (2401406,2401259):
 if not client.has_budget:break
 time.sleep(6.3)
 try:
  rows=client.get(f"/cs2/maps/cs2-match-{mid}-map-1/rounds")
  print("CHECK rounds",mid,type(rows),str(rows)[:800])
 except CitoError as exc:
  print("CHECK error rounds",mid,exc.status)
  if exc.status in (401,403,429):break

