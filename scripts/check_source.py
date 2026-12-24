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
for r in changed.head(52).itertuples():
    print('CHANGE',r.start_time,r.player,r.team,r.opponent,r.market,r.status_old,r.status,r.matchid,r.actual,r.note,flush=True)
assert changed[changed.status_old.isin(['graded','void'])].empty
