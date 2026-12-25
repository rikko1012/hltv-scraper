import os, collections
from hltv_scraper.db import Database
from hltv_scraper import hs_fixtures as f, hs_backup as hs
from hltv_scraper.hs_recovery import GAPS
from hltv_scraper.sources.cito import CitoClient
db=Database({"dsn":os.environ["HLTV_DB_DSN"]},waits=())
db.con.set_session(readonly=True)
with db.con, db.con.cursor() as c:
 c.execute("SELECT mapstatsid,playerid,k,hs FROM map_headshots WHERE mapstatsid=ANY(%s) ORDER BY mapstatsid,playerid",([246999,247000,247001,247002,247007,247014,247015,247016],))
 maps={}
 for sid,p,k,h in c.fetchall():maps.setdefault(sid,[]).append((p,k,h))
 for sid,rows in maps.items():
  chk=0
  for r in rows:
   for v in r:chk=(chk*31+v)%1000000007
  print('CHECK map',sid,len(rows),chk)
 c.execute("SELECT matchid,book,status,result,player,maps,line,actual,map_values FROM prop_grades WHERE market='headshots' AND matchid=ANY(%s) ORDER BY matchid,book,player",([2401259,2401406,2401407],))
 out=c.fetchall()
 print('CHECK summary',len(out),collections.Counter((r[0],r[1],r[2],r[3]) for r in out))
 for row in out:print("CHECK line","|".join(map(str,row)))
 c.execute("SELECT market,status,matchid,count(*),count(actual) FROM prop_grades WHERE start_time='2026-12-25T09:00:00Z' AND (team='The Huns' OR opponent='The Huns') GROUP BY 1,2,3")
 print("CHECK defaults",c.fetchall())
 c.execute(GAPS)
 print("CHECK remaining",c.fetchall()[:5])
 c.execute("SELECT count(*) FILTER (WHERE status='pending' AND start_time<now()-interval '6 hours'), count(*) FILTER (WHERE status='no_match' AND start_time>='2026-12-01'), max(updated_at) FROM prop_grades WHERE market='headshots'")
 print("CHECK overdue",c.fetchall())
client=CitoClient.from_env(reserve=80)
data=client.scoreboards([2401259,2401262])
d=data[2401259]
rows=[p for m in d['maps'] for p in m['playerStats']]

with db.con, db.con.cursor() as c:
 c.execute("SELECT number,mapid,mapstatsid FROM match_maps WHERE matchid=2401259")
 for num,mp,sid in c.fetchall():
  c.execute('SELECT ps.playerid,ps.teamid,ps.k,ps.d,p.name FROM player_stats ps JOIN players p USING(playerid) WHERE matchid=2401259 AND mapid=%s AND sideid=0',(mp,))
  local=c.fetchall()
  c.execute("SELECT teamid,score FROM matches WHERE matchid=2401259 AND mapid=%s AND sideid=0",(mp,))
  score=c.fetchall()
  s=d["maps"][num-1]
  bound=hs.bind_steam_ids(2401259,num,d,rows,local,score)
  hits=hs.verified(2401259,num,s["mapName"],d,bound,[p[:3] for p in local])
  print("CHECK bound",num,len(bound),len(hits),len(set(maps[sid]) & set(hits)))
  print("CHECK cross",num,score,d["team1Id"],s["team1Score"],d["team2Id"],s["team2Score"],local)
  print("CHECK api",num,[(r["playerName"],r["teamId"],r["kills"],r["deaths"],r["player"]["nickname"]) for r in s['playerStats']])
planned=f.due(db)
print("CHECK due",[(x.mid,x.key,x.defaulted) for x in planned])
for x in planned:
 if x.mid==2401262:
  d=data[x.mid]
  print("CHECK forfeit",f.preplay_default(x,d),[(k,d.get(k)) for k in ('team1Score','team2Score','resultType')],{k:d['maps'][0].get(k) for k in ('id','playerStats','statsEligible','resultType','forfeitStage','team1Score','team2Score','status','roundsPlayed','isForfeit')})

