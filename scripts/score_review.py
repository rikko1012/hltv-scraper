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

 c.execute("SELECT matchid,url FROM raw_pages WHERE matchid in (2401259,2401406,2401407) ORDER BY matchid")
 urls=c.fetchall()
 print("CHECK hltv",urls)
 c.execute("SELECT market,status,matchid,count(*) FROM prop_grades WHERE matchid=2401262 GROUP BY 1,2,3")
 print("CHECK wxm",c.fetchall())
 c.execute("select matchid,teamid,name,sideid,mapid,score FROM matches join teams using(teamid) where matchid in (2401259,2401406,2401407) and sideid=0 order by 1,5,2")
 print('CHECK teams',c.fetchall())
from hltv_scraper import hs_scoreboard as sb
import time
total=0
for mid,url in urls:
 # public scoreboards on GitHub's normal network path, never write to the database
 try:
  detail=sb.fetch(mid,url)
  count=sb.apply(db,mid,detail,dry=True)
  print("CHECK scoreboard",mid,count)
  assert count[0]==0 and count[1]==count[2] and count[2]>=20
  total+=count[2]
 except (ValueError,KeyError,TypeError,FileNotFoundError) as e:
  print('CHECK reject',mid,type(e).__name__,str(e)[:110])
 except OSError as e:
  print('CHECK stop',mid,type(e).__name__,str(e)[:110])
  break
 time.sleep(2)
print('CHECK identical',total)
assert total>=40

