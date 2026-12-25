import gzip,os,re,time
from bs4 import BeautifulSoup
import psycopg2
from hltv_scraper.sources.cito import CitoClient,CitoError
from hltv_scraper.hs_recovery import GAPS
from hltv_scraper.hs_backup import verified
con=psycopg2.connect(os.environ['HLTV_DB_DSN'],connect_timeout=15)
con.set_session(readonly=True)
client=CitoClient.from_env(reserve=80)
with con, con.cursor() as c:
 c.execute(GAPS+" ORDER BY waiting DESC LIMIT 10")
 due=c.fetchall()
 print("CHECK due",due)
 c.execute("SELECT team,opponent,matchid,start_time, status,note,count(*) FROM prop_grades WHERE market='headshots' AND start_time>now()-interval '3 days' GROUP BY 1,2,3,4,5,6")
 for row in c.fetchall(): print("CHECK grades",row)
 c.execute("SELECT key,value,updated_at FROM scraper_state WHERE key IN ('map-scan:overview','hs-api-budget:'||to_char(now(),'YYYY-MM'),'demo-refused') OR key LIKE 'hs-api-check:2401%' ORDER BY updated_at DESC LIMIT 10")
 for row in c.fetchall():print("CHECK state",row)
 if not due:raise SystemExit
 batch=client.scoreboards([x[0] for x in due])
 print('CHECK credits',client.monthly_remaining)
 for mid,_,waiting in due:
  c.execute("SELECT url,html_gz FROM raw_pages WHERE matchid=%s",(mid,))
  page=c.fetchone()
  if page and page[1]:
   html=gzip.decompress(bytes(page[1])).decode(errors='replace')
   tree=BeautifulSoup(html,"html.parser")
   print("CHECK raw",mid,page[0],len(html),[s[:100] for s in sorted(set(re.findall(r'.{0,38}(?:headshots?|\(hs\)|\bhs\b).{0,45}',html,flags=re.I)))[:12]])
   print("CHECK cols",[[v.get_text(strip=True) for v in row.select("td,th")] for row in tree.select('table.totalstats tr')[:2]])
  c.execute("""SELECT mm.number,mm.mapid,mm.mapstatsid,m.name,mo.source FROM match_maps mm JOIN maps m USING(mapid)
                       JOIN match_overview mo USING(matchid) WHERE mm.matchid=%s ORDER BY number""",(mid,))
  maps=c.fetchall()
  print("CHECK maps",mid,maps)
  c.execute("SELECT mapstatsid,kind,attempts,left(last_error,100),not_before FROM mapstats_page_status WHERE mapstatsid=ANY(%s)",([x[2] for x in maps],))
  print("CHECK overview", c.fetchall())
  detail=batch.get(mid,{})
  print('CHECK detail',mid,detail.get('status'),list(detail.keys()))
  for num,mapid,sid,name,src in maps:
   c.execute("SELECT ps.playerid,ps.teamid,ps.k,p.name,h.hs FROM player_stats ps JOIN players p USING(playerid) LEFT JOIN map_headshots h ON h.mapstatsid=%s AND h.playerid=ps.playerid AND h.matchid=ps.matchid WHERE ps.matchid=%s AND ps.mapid=%s AND ps.sideid=0 ORDER BY ps.playerid",(sid,mid,mapid))
   roster=c.fetchall()
   print('CHECK roster',mid,num,roster)
   for m in detail.get("maps") or []:
    if m.get("mapNumber")!=num:continue
    print('CHECK match',mid,num,{k:m.get(k) for k in ('id','mapName','mapNameCanonical','status','statsEligible','resultType','isForfeit','team1Score','team2Score')})
    rows=m.get("playerStats") or []
    print('CHECK stats',mid,num,[(r.get('playerId'),r.get('teamId'),r.get('kills'),r.get('headshots'),r.get('statsEligible')) for r in rows])
    print('CHECK verified',len(verified(mid,num,name,detail,rows,[r[:3] for r in roster])))
    if rows: print('CHECK keys',list(rows[0]))
  if waiting and client.has_budget and client.monthly_remaining and client.monthly_remaining>90:
   time.sleep(6.4)
   try:
    rows=client.get(f"/cs2/matches/cs2-match-{mid}/player-stats")
    print('CHECK separate',mid,len(rows or []),[(r.get("mapId"),r.get('kills'),r.get('headshots')) for r in (rows or [])][:24])
   except CitoError as ex: print('CHECK error',ex.status)
