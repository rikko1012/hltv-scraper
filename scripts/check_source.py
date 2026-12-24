from hltv_scraper.props.grade import grade,load_stats,closing_lines,team_key
from hltv_scraper.db import Database
from zoneinfo import ZoneInfo
import pandas as pd
import os
from datetime import timedelta
tz=ZoneInfo("America/New_York")
history=pd.read_csv('/tmp/history.csv',dtype={'line_id':str})
old=pd.read_csv('/tmp/graded.csv',dtype={'line_id':str})
starts=pd.to_datetime(history['start_time'],errors='coerce').dropna()
with Database({"dsn":os.environ["DSN"]},waits=()) as db:
    db.con.set_session(readonly=True)
    stats=load_stats(db,starts.min().date()-timedelta(days=1),starts.max().date()+timedelta(days=1))
new=grade(history,stats,tz=tz)
for r in closing_lines(history,tz).itertuples():
    if r.start_time[:10]=='2026-12-10' and team_key(r.team) in ['nicetry','acend']:
        print('ANCHOR',r.player,r.start_time,r.seen_utc<r.start_utc)
a=old.merge(new,on=['book','line_id'],suffixes=('_old',''))
changed=a[(a.status_old!=a.status)|(a.actual_old.fillna(-1)!=a.actual.fillna(-1))|(a.result_old.fillna('')!=a.result.fillna(''))|(a.matchid_old.fillna(-1)!=a.matchid.fillna(-1))]
print('TOTAL',len(history),len(stats),len(old),len(new),len(a),len(changed),flush=True)
print('COUNTS',changed.groupby(['status_old','status','market']).size().to_dict(),flush=True)
for k,g in changed.groupby(['matchid','team','opponent','status']):
    print('SET',k,len(g),flush=True)
    if k[3]=='graded':
        for x in g.itertuples():
            alias={'ayukiii':(25807,13027),'latt1kk':(20700,13592)}.get(x.player.lower())
            mask=(stats.playerid.eq(alias[0]) & stats.teamid.eq(alias[1])) if alias else stats.player.str.lower()==x.player.lower()
            t=stats[(stats.matchid==x.matchid) & mask].sort_values('number')
            assert len(t)>0
            vals=t[t.number<=int(str(x.maps).split('-')[-1])]
            if '-' not in str(x.maps): vals=vals[vals.number==int(x.maps)]
            col='hs' if x.market=='headshots' else 'k_page'
            assert vals.number.is_unique and vals.k_page.notna().all() and ((vals.k_stats==vals.k_page)|vals.k_stats.isna()).all()
            assert vals[col].notna().all() and vals[col].sum()==x.actual
            assert x.result==('higher' if x.actual>x.line else 'lower' if x.actual<x.line else 'push')
for r in changed[changed.start_time>="2026-12-10"].itertuples():
    print('CHANGE',r.start_time,r.player,r.team,r.opponent,r.market,r.status_old,r.status,r.matchid,r.actual,r.note,flush=True)
assert changed[changed.status_old=='graded'].empty
v=changed[changed.status_old=='void']
print('PREVIOUS VOID',len(v),v.player.value_counts().to_dict(),v.status.value_counts().to_dict())
assert v.player.eq('ayukiii').all() and v.status.eq('graded').all() and v.matchid_old.eq(v.matchid).all()
print('PASS strict identities and totals')
