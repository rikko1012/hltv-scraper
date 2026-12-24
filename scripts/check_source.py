import copy, gzip, os, re, time, psycopg2
from collections import Counter
from hltv_scraper.sources.cito import CitoClient,CitoError,embedded_stats,to_match
from hltv_scraper.hs_backup import apply
from hltv_scraper.hs_recovery import GAPS
from hltv_scraper.db import Database
from hltv_scraper.parsers.common import map_key
con=psycopg2.connect(os.environ["DSN"])
con.set_session(readonly=True,autocommit=True)
cur=con.cursor()
cur.execute("SET statement_timeout = 8000")
cur.execute("""SELECT matchid,html_gz FROM raw_pages WHERE matchid IN (2401112,2401425,2401418,2401417,2401114)""")
for mid,buf in cur.fetchall():
    html=gzip.decompress(bytes(buf)).decode("utf-8")
    counts={k:len(re.findall(k,html,re.I)) for k in ['headshot',r'\bhs\b','head_shot','data-hs','killshs','mapstatsid','gamelog','killfeed','kills','playerstats','data-kill','demo']}
    print("ARCHIVE",mid,counts,flush=True)
cur.execute("""SELECT mo.source,mo.date,count(*),count(mm.mapstatsid),count(*) filter(where h.n=10),count(*) filter(where m.n=10),count(*) filter(where mp.html_gz is not null)
from match_overview mo join match_maps mm using(matchid)
left join lateral (select count(*) n from map_headshots h where h.mapstatsid=mm.mapstatsid)h on true
left join lateral (select count(*) n from map_player_stats ps where ps.mapstatsid=mm.mapstatsid and ps.sideid=0 and ps.hs is not null)m on true
left join mapstats_pages mp on mp.mapstatsid=mm.mapstatsid and mp.kind='overview'
where mo.date>=current_date-6 group by 1,2 order by 2 desc""")
print("ARCHIVE_COUNT",cur.fetchall())
db=Database({"dsn":"host=127.0.0.1 port=5432 dbname=trial user=postgres password=postgres"},waits=())
db.init_schema()
client=CitoClient.from_env(reserve=150)
mid=2401112
path=f'/cs2/matches/cs2-match-{mid}'
dt=client.get(path)
stats=embedded_stats(dt)
print('DETAIL',dt['id'],dt.get('status'),dt.get('bestOf'),len(stats or []),flush=True)
if stats is None:
    time.sleep(6.4)
    stats=client.get(path+'/player-stats')
print('REMAINING',client.monthly_remaining,flush=True)
cur.execute("""SELECT mm.number, m.name,mm.mapstatsid,ps.playerid,ps.teamid,ps.k,h.hs
FROM match_maps mm JOIN maps m USING(mapid) JOIN player_stats ps ON ps.matchid=mm.matchid AND ps.mapid=mm.mapid AND ps.sideid=0
JOIN map_headshots h ON h.mapstatsid=mm.mapstatsid AND h.playerid=ps.playerid AND h.matchid=mm.matchid
WHERE mm.matchid=%s""",(mid,))
base=cur.fetchall()
assert len(base)==30
expected={(n,map_key(name),p,t,k,h) for n,name,sid,p,t,k,h in base}
for m in dt.get('maps',[]):
    print('MAP',m.get('mapName'),m.get('mapNumber'),m.get('status'),m.get('resultType'),m.get('team1Score'),m.get('team2Score'),flush=True)
m=to_match(dt,stats)
received={(mm.number,map_key(mm.map),*r) for mm in m.maps for r in mm.feed_headshots}
print('PARITY',len(received),len(expected-received),len(received-expected),flush=True)
assert received==expected
db.save_match(m,source='cito')
with db.con,db.con.cursor() as lc:
    lc.execute("select count(*) from feed_map_hs")
    assert lc.fetchone()==(30,)
    lc.execute(GAPS)
    assert not lc.fetchall()
    lc.execute("delete from feed_map_hs")
    lc.execute(GAPS)
    assert len(lc.fetchall())==1
assert apply(db,mid,dt,stats,dry=False)==(30,0)
assert apply(db,mid,dt,stats,dry=False)==(0,30)
with db.con,db.con.cursor() as lc:
    lc.execute("delete from feed_map_hs")
    for n,sid in set((n,sid) for n,name,sid,p,t,k,h in base):
        lc.execute("update match_maps set mapstatsid=%s where matchid=%s and number=%s",(sid,mid,n))
    lc.execute("update match_overview set source='hltv' where matchid=%s",(mid,))
assert apply(db,mid,dt,stats,dry=False)==(30,0)
assert apply(db,mid,dt,stats,dry=False)==(0,30)
with db.con,db.con.cursor() as lc:
    lc.execute("select mapstatsid,playerid,k,hs from map_headshots")
    assert set(lc.fetchall())=={(s,p,k,h) for n,ma,s,p,t,k,h in base}
    lc.execute(GAPS)
    assert not lc.fetchall()
print('PASS real 30/30 official values, rerun unchanged, both paths, no live writes',flush=True)

