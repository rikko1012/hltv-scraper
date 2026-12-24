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

from psycopg2.extras import execute_values
from hltv_scraper import hs_receipts,hs_coverage
from hltv_scraper.db import Database
from hltv_scraper.props.grade import grade,load_stats
from hltv_scraper.hs_recovery import publication_state
from scripts.hs_ready import check
import gzip,re,collections,pandas as pd
from zoneinfo import ZoneInfo
from datetime import date
assert c.readonly
cur.execute("SHOW transaction_read_only")
assert cur.fetchone()[0]=="on"
run("missing", "SELECT "+hs_coverage.MISSING_COUNT)
run("incidents","SELECT count(*) FROM ("+GAPS+")g")
print('VERIFY publication',publication_state(cur),flush=True)
cur.execute("""SELECT DISTINCT mm.matchid FROM match_maps mm JOIN scraper_state s ON s.key='verified-hs:'||mm.mapstatsid ORDER BY 1""")
ids=[x[0] for x in cur.fetchall()]
assert len(ids)>0 and len(ids)<100
cur.execute("""SELECT mm.mapstatsid,h.matchid,h.playerid,h.k,h.hs FROM match_maps mm
JOIN map_headshots h ON h.matchid=mm.matchid AND h.mapstatsid=mm.mapstatsid
JOIN scraper_state s ON s.key='verified-hs:'||mm.mapstatsid WHERE mm.matchid=ANY(%s)""",(ids,))
ref=set(cur.fetchall())
cur.execute("SELECT matchid,html_gz FROM raw_pages WHERE matchid=ANY(%s)",(ids,))
cases=collections.Counter()
for mid,b in cur.fetchall():
    html=gzip.decompress(bytes(b)).decode("utf-8",errors="replace")
    cases["download_links"]+=bool(re.search('download/demo/',html))
    cases["third_party_replay_links"]+=bool(re.search('https?://[^/]+/[^ <>"]+\\.dem',html))
    cases["player HS columns"]+=bool(re.search(r'st-kills|data-headshot|data-hs=',html))
print("VERIFY original pages",len(ids),cases,flush=True)
db=Database({"dsn":"host=127.0.0.1 port=5432 dbname=trial user=postgres password=postgres"},waits=())
assert db.con.info.host=='127.0.0.1' and db.con.info.dbname=='trial'
db.init_schema()
with db.con,db.con.cursor() as w:
    for tbl,fields,where in [
        ('maps','mapid,name','mapid in (select mapid from matches where matchid=ANY(%s))'),
        ('teams','teamid,name','teamid in (select teamid from player_stats where matchid=ANY(%s))'),
        ('players','playerid,name','playerid in (select playerid from player_stats where matchid=ANY(%s))'),
        ('match_overview','matchid,event,date,source','matchid=ANY(%s)'),
        ('matches','matchid,teamid,mapid,sideid,score','matchid=ANY(%s)'),
        ('match_maps','matchid,number,mapid,mapstatsid,url','matchid=ANY(%s)'),
        ('player_stats','matchid,playerid,teamid,mapid,sideid,k','matchid=ANY(%s) AND sideid=0'),
        ('scraper_state','key,value',"key in (select 'verified-hs:'||mapstatsid from match_maps where matchid=ANY(%s))")
    ]:
        cur.execute("SELECT "+fields+" FROM "+tbl+" WHERE "+where,(ids,))
        rows=cur.fetchall()
        assert rows
        execute_values(w,"INSERT INTO "+tbl+"("+fields+") VALUES %s ON CONFLICT DO NOTHING",rows)
    w.execute(GAPS)
    print('VERIFY blank',len(w.fetchall()),len(ref),len(ids),flush=True)
assert hs_receipts.restore(db,GAPS,dry=True)==0
restored=hs_receipts.restore(db,GAPS,dry=False)
rerun=hs_receipts.restore(db,GAPS,dry=False)
with db.con,db.con.cursor() as w:
    w.execute("SELECT mapstatsid,matchid,playerid,k,hs from map_headshots")
    got=set(w.fetchall())
    assert got==ref and len(got)==restored and rerun==0
    w.execute(GAPS)
    print("VERIFY restored",restored,"unchanged",rerun,"open",len(w.fetchall()),flush=True)
    ready,rev=check(w)
    assert rev and ready
    assert check(w)==(True,rev)
history=pd.read_csv('/tmp/history.csv',dtype={'line_id':str})
history=history[history.start_time>='2026-12-19']
last=pd.read_csv('/tmp/graded.csv',dtype={'line_id':str})
last=last[(last.market=='headshots')&last.matchid.isin(ids)]
stats=load_stats(db,date(2026,12,19),date(2026,12,27))
out=grade(history,stats,tz=ZoneInfo('America/New_York'))
out=out[(out.market=='headshots') & out.matchid.isin(ids)]
def snapshot(df):
    return {(r.book,r.line_id,r.market,r.maps,float(r.line)): (r.player,r.status, r.result if r.status=='graded' else '', int(r.actual) if r.status=='graded' else None,int(r.matchid)) for r in df.itertuples()}
expected=snapshot(last)
actual=snapshot(out)
print("VERIFY grades",len(expected),len(actual),len(set(expected.items())-set(actual.items())),len(set(actual.items())-set(expected.items())),flush=True)
assert expected==actual
out=out.copy()
out.start_time=pd.to_datetime(out.start_time).dt.tz_localize('America/New_York').dt.tz_convert('UTC')
db.save_props(pd.DataFrame(),out,None,hs_revision=rev)
with db.con,db.con.cursor() as w:
    assert check(w)==(False,None)
    w.execute("SELECT status,count(*) FROM prop_grades GROUP BY 1")
    print("VERIFY posted",w.fetchall(),flush=True)
    print("PASS all score rows, no duplicate grading request, read-only live connection",flush=True)
